import Foundation
#if canImport(UIKit)
import UIKit
#endif

/// File descriptor used by the C signal handler. A `@convention(c)` signal
/// handler cannot capture context, so it reaches the open marker fd through
/// this file-scope global. Only async-signal-safe calls touch it.
private var _clawdmonSignalFD: Int32 = -1

/// Clawdmon Apple SDK — drop-in error & crash capture for iOS / iPadOS / macOS.
///
/// Two lines to instrument an app (e.g. in `App.init()` or `application(_:didFinishLaunching...)`):
///
///     Clawdmon.start(
///         dsn: "http://localhost:5305",          // simulator
///         // dsn: "http://10.0.0.42:5305",        // device -> your Mac's LAN IP
///         release: "ADIO@1.4.0",
///         commit: "abc1234"
///     )
///
/// What it captures:
///   * Uncaught `NSException`s (ObjC + bridged) via `NSSetUncaughtExceptionHandler`.
///   * Fatal signals (SIGABRT/SIGSEGV/...) — best effort; see the caveat below.
///   * Handled Swift errors you report with `Clawdmon.capture(_:)`.
///
/// Reliability model: a crashing process cannot finish a network request, so
/// crash events are written to disk inside the handler and **flushed on the
/// next launch**. Handled (non-fatal) captures are sent immediately.
///
/// (Class = ViewModel/manager per house conventions; the event payloads are
/// structs / StateHolders.)
public final class Clawdmon {

    public static let sdkVersion = "1.0.0"

    /// Shared instance. The C-function exception/signal handlers can't capture
    /// context, so they reach the client through this static reference.
    public private(set) static var shared: Clawdmon?

    private let endpoint: URL
    private let release: String?
    private let commit: String?
    private let environment: String
    private let session: URLSession
    private let appImage: String?
    private let queueDir: URL

    private let lock = NSLock()
    private var breadcrumbs: [ClawdmonBreadcrumb] = []
    private let maxBreadcrumbs = 50

    private init(endpoint: URL, release: String?, commit: String?,
                 environment: String) {
        self.endpoint = endpoint
        self.release = release
        self.commit = commit ?? ProcessInfo.processInfo.environment["CLAWDMON_COMMIT"]
        self.environment = environment
        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = 8
        self.session = URLSession(configuration: cfg)
        self.appImage = (Bundle.main.executableURL?.lastPathComponent)
        let caches = FileManager.default.urls(for: .cachesDirectory,
                                              in: .userDomainMask).first
            ?? URL(fileURLWithPath: NSTemporaryDirectory())
        self.queueDir = caches.appendingPathComponent("clawdmon-queue", isDirectory: true)
        try? FileManager.default.createDirectory(at: queueDir,
                                                 withIntermediateDirectories: true)
    }

    // MARK: - Public API

    /// Configure Clawdmon and install crash handlers. Safe to call once at launch.
    /// - Parameter captureSignals: install fatal-signal handlers (SIGSEGV/…).
    ///   Off by default: signal handlers run in a restricted, not
    ///   async-signal-safe context. When on, the handler does only an
    ///   async-signal-safe `write(2)` of the signal number to a marker file,
    ///   which is converted into an event on the next launch (native frames
    ///   still come from the OS `.ips` report). Managed `NSException`s and
    ///   `capture(_:)` are always reliable.
    @discardableResult
    public static func start(dsn: String,
                             release: String? = nil,
                             environment: String = "production",
                             commit: String? = nil,
                             installHandlers: Bool = true,
                             captureSignals: Bool = false) -> Clawdmon? {
        guard var comps = URLComponents(string: dsn) else {
            NSLog("[Clawdmon] invalid dsn: \(dsn)")
            return nil
        }
        // Normalize DSN -> ingest endpoint.
        if comps.path.isEmpty || comps.path == "/" {
            comps.path = "/events"
        }
        // Append source=native without clobbering any query the caller passed.
        var items = comps.queryItems ?? []
        if !items.contains(where: { $0.name == "source" }) {
            items.append(URLQueryItem(name: "source", value: "native"))
        }
        comps.queryItems = items
        guard let url = comps.url else { return nil }

        let client = Clawdmon(endpoint: url, release: release, commit: commit,
                              environment: environment)
        shared = client
        client.recoverPreviousSignalCrash()  // turn a crash marker into an event
        client.flushQueue()                  // send anything from a previous crash
        if installHandlers { client.installHandlers(captureSignals: captureSignals) }
        client.addBreadcrumb("Clawdmon started", category: "lifecycle")
        return client
    }

    /// Record a handled (non-fatal) error and send it immediately.
    public static func capture(_ error: Error,
                               extraFrames: [String]? = nil) {
        shared?.captureError(error, extraFrames: extraFrames)
    }

    /// Record a breadcrumb (logs, navigation, network) for the next event.
    public static func addBreadcrumb(_ message: String, category: String = "",
                                     level: String = "info") {
        shared?.addBreadcrumb(message, category: category, level: level)
    }

    // MARK: - Capture

    func addBreadcrumb(_ message: String, category: String = "",
                       level: String = "info") {
        lock.lock(); defer { lock.unlock() }
        breadcrumbs.append(ClawdmonBreadcrumb(timestamp: Self.now(),
                                              category: category,
                                              level: level, message: message))
        if breadcrumbs.count > maxBreadcrumbs { breadcrumbs.removeFirst() }
    }

    func captureError(_ error: Error, extraFrames: [String]?) {
        let symbols = extraFrames ?? Thread.callStackSymbols
        let ns = error as NSError
        let event = makeEvent(type: "\(type(of: error))",
                              message: "\(ns.domain): \(ns.localizedDescription)",
                              symbols: symbols)
        send(event)              // handled error: not fatal, send now
    }

    /// Build a normalized event from the current process/device context.
    func makeEvent(type: String, message: String, symbols: [String]) -> ClawdmonEvent {
        lock.lock(); let crumbs = breadcrumbs; lock.unlock()
        return ClawdmonEvent(
            exception_type: type,
            message: message,
            frames: StackParser.frames(from: symbols, appImage: appImage),
            release: release,
            commit: commit,
            runtime: Self.runtimeDescription(),
            environment: environment,
            server_name: Self.deviceModel(),
            timestamp: Self.now(),
            breadcrumbs: crumbs,
            tags: ["device": Self.deviceModel(), "simulator": "\(Self.isSimulator)"],
            sdk_version: Self.sdkVersion
        )
    }

    // MARK: - Crash handlers

    private var signalMarkerPath: URL {
        queueDir.appendingPathComponent("last-signal.marker")
    }

    func installHandlers(captureSignals: Bool) {
        // NSException handlers run in a normal-ish context; building/persisting
        // an event here is acceptable (the process is ending, not signal-trapped).
        NSSetUncaughtExceptionHandler { exception in
            Clawdmon.shared?.handleException(exception)
        }
        guard captureSignals else { return }
        // Open the marker fd up front; the signal handler must NOT call open().
        _clawdmonSignalFD = open(signalMarkerPath.path,
                                 O_WRONLY | O_CREAT | O_TRUNC, 0o644)
        guard _clawdmonSignalFD >= 0 else { return }
        for sig in [SIGABRT, SIGILL, SIGSEGV, SIGFPE, SIGBUS, SIGTRAP] {
            signal(sig) { signo in
                // ASYNC-SIGNAL-SAFE ONLY: write the signal number, then re-raise
                // so the OS still produces its native .ips crash report.
                if _clawdmonSignalFD >= 0 {
                    var n = signo
                    _ = withUnsafeBytes(of: &n) {
                        write(_clawdmonSignalFD, $0.baseAddress, $0.count)
                    }
                    fsync(_clawdmonSignalFD)
                }
                signal(signo, SIG_DFL)
                raise(signo)
            }
        }
    }

    private func handleException(_ exception: NSException) {
        let event = makeEvent(type: exception.name.rawValue,
                              message: exception.reason ?? exception.name.rawValue,
                              symbols: exception.callStackSymbols)
        persist(event)            // dying process: persist, flush next launch
    }

    /// If a previous run left a signal marker, turn it into an event to flush.
    private func recoverPreviousSignalCrash() {
        let path = signalMarkerPath
        guard let data = try? Data(contentsOf: path) else { return }
        defer { try? FileManager.default.removeItem(at: path) }
        guard data.count >= MemoryLayout<Int32>.size else { return }
        let signo = data.withUnsafeBytes { $0.load(as: Int32.self) }
        let event = makeEvent(
            type: "Signal",
            message: "App terminated by fatal signal \(signo) "
                + "(\(Self.signalName(signo))) on a previous launch. "
                + "See the OS .ips crash report for native frames.",
            symbols: [])
        persist(event)
    }

    // MARK: - Transport + offline queue

    private func send(_ event: ClawdmonEvent) {
        guard let body = try? JSONEncoder().encode(event) else { return }
        var req = URLRequest(url: endpoint)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = body
        session.dataTask(with: req) { _, _, _ in /* fire-and-forget */ }.resume()
    }

    /// Write an event to the on-disk queue (used at crash time).
    private func persist(_ event: ClawdmonEvent) {
        guard let data = try? JSONEncoder().encode(event) else { return }
        let name = "\(Int(Date().timeIntervalSince1970 * 1000))-\(UUID().uuidString).json"
        let url = queueDir.appendingPathComponent(name)
        try? data.write(to: url, options: .atomic)
    }

    /// On launch, send (and remove) any events persisted by a previous crash.
    private func flushQueue() {
        let fm = FileManager.default
        guard let files = try? fm.contentsOfDirectory(at: queueDir,
                includingPropertiesForKeys: nil) else { return }
        for url in files where url.pathExtension == "json" {
            guard let data = try? Data(contentsOf: url) else { continue }
            var req = URLRequest(url: endpoint)
            req.httpMethod = "POST"
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = data
            session.dataTask(with: req) { _, resp, err in
                // Only delete on a successful POST so we don't lose crashes.
                if err == nil, let http = resp as? HTTPURLResponse,
                   (200..<300).contains(http.statusCode) {
                    try? FileManager.default.removeItem(at: url)
                }
            }.resume()
        }
    }

    // MARK: - Environment helpers

    static func now() -> String {
        let f = ISO8601DateFormatter()
        return f.string(from: Date())
    }

    static var isSimulator: Bool {
        #if targetEnvironment(simulator)
        return true
        #else
        return false
        #endif
    }

    static func runtimeDescription() -> String {
        #if canImport(UIKit)
        let d = UIDevice.current
        return "\(d.systemName) \(d.systemVersion)"
        #else
        let v = ProcessInfo.processInfo.operatingSystemVersionString
        return "macOS \(v)"
        #endif
    }

    static func deviceModel() -> String {
        #if canImport(UIKit)
        return UIDevice.current.model
        #else
        return Host.current().localizedName ?? "mac"
        #endif
    }

    static func signalName(_ signo: Int32) -> String {
        switch signo {
        case SIGABRT: return "SIGABRT"
        case SIGILL: return "SIGILL"
        case SIGSEGV: return "SIGSEGV"
        case SIGFPE: return "SIGFPE"
        case SIGBUS: return "SIGBUS"
        case SIGTRAP: return "SIGTRAP"
        default: return "SIG\(signo)"
        }
    }
}
