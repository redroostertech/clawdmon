import Foundation
#if canImport(UIKit)
import UIKit
#endif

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
    @discardableResult
    public static func start(dsn: String,
                             release: String? = nil,
                             environment: String = "production",
                             commit: String? = nil,
                             installHandlers: Bool = true) -> Clawdmon? {
        guard var comps = URLComponents(string: dsn) else {
            NSLog("[Clawdmon] invalid dsn: \(dsn)")
            return nil
        }
        // Normalize DSN -> ingest endpoint.
        if comps.path.isEmpty || comps.path == "/" {
            comps.path = "/events"
        }
        comps.queryItems = [URLQueryItem(name: "source", value: "native")]
        guard let url = comps.url else { return nil }

        let client = Clawdmon(endpoint: url, release: release, commit: commit,
                              environment: environment)
        shared = client
        client.flushQueue()                 // send anything from a previous crash
        if installHandlers { client.installHandlers() }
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

    func installHandlers() {
        NSSetUncaughtExceptionHandler { exception in
            Clawdmon.shared?.handleException(exception)
        }
        for sig in [SIGABRT, SIGILL, SIGSEGV, SIGFPE, SIGBUS, SIGTRAP] {
            signal(sig) { signo in
                Clawdmon.shared?.handleSignal(signo)
                // Restore default handler and re-raise so the OS still produces
                // its own crash report and the process terminates normally.
                signal(signo, SIG_DFL)
                raise(signo)
            }
        }
    }

    private func handleException(_ exception: NSException) {
        let symbols = exception.callStackSymbols
        let name = exception.name.rawValue
        let event = makeEvent(type: name,
                              message: exception.reason ?? name,
                              symbols: symbols)
        persist(event)            // dying process: persist, flush next launch
    }

    private func handleSignal(_ signo: Int32) {
        // NOTE: signal handlers run in a restricted context; this is best
        // effort. We avoid network here and only persist a minimal event.
        let event = makeEvent(type: "Signal",
                              message: "Fatal signal \(signo) (\(Self.signalName(signo)))",
                              symbols: Thread.callStackSymbols)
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
