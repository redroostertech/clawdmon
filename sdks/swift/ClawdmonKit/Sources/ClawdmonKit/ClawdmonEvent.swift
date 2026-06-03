import Foundation

/// A single stack frame, matching the Clawdmon normalized schema.
/// (Struct = StateHolder per house conventions.)
public struct ClawdmonFrame: Codable, Sendable {
    public var function: String?
    public var filename: String?
    public var lineno: Int?
    public var module: String?
    public var in_app: Bool

    public init(function: String? = nil, filename: String? = nil,
                lineno: Int? = nil, module: String? = nil, in_app: Bool = true) {
        self.function = function
        self.filename = filename
        self.lineno = lineno
        self.module = module
        self.in_app = in_app
    }
}

/// A breadcrumb leading up to an error (repro fuel).
public struct ClawdmonBreadcrumb: Codable, Sendable {
    public var timestamp: String
    public var category: String
    public var level: String
    public var message: String

    public init(timestamp: String, category: String, level: String, message: String) {
        self.timestamp = timestamp
        self.category = category
        self.level = level
        self.message = message
    }
}

/// The normalized error event sent to the Clawdmon ingest endpoint.
/// Field names mirror `clawdmon.schema.ErrorEvent` exactly so the server
/// accepts it as `source=native` with no translation.
public struct ClawdmonEvent: Codable, Sendable {
    public var exception_type: String
    public var message: String
    public var frames: [ClawdmonFrame]
    public var release: String?
    public var commit: String?
    public var language: String
    public var runtime: String?
    public var environment: String
    public var server_name: String?
    public var timestamp: String
    public var breadcrumbs: [ClawdmonBreadcrumb]
    public var tags: [String: String]
    public var sdk_name: String
    public var sdk_version: String
    public var source: String

    public init(exception_type: String,
                message: String,
                frames: [ClawdmonFrame],
                release: String?,
                commit: String?,
                language: String = "swift",
                runtime: String?,
                environment: String,
                server_name: String?,
                timestamp: String,
                breadcrumbs: [ClawdmonBreadcrumb],
                tags: [String: String] = [:],
                sdk_name: String = "clawdmon-apple",
                sdk_version: String,
                source: String = "native") {
        self.exception_type = exception_type
        self.message = message
        self.frames = frames
        self.release = release
        self.commit = commit
        self.language = language
        self.runtime = runtime
        self.environment = environment
        self.server_name = server_name
        self.timestamp = timestamp
        self.breadcrumbs = breadcrumbs
        self.tags = tags
        self.sdk_name = sdk_name
        self.sdk_version = sdk_version
        self.source = source
    }
}
