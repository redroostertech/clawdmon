// swift-tools-version:5.9
import PackageDescription

let package = Package(
    name: "ClawdmonKit",
    platforms: [
        .iOS(.v15),
        .macCatalyst(.v15),
        .macOS(.v12),
        .tvOS(.v15),
    ],
    products: [
        .library(name: "ClawdmonKit", targets: ["ClawdmonKit"]),
    ],
    targets: [
        .target(name: "ClawdmonKit"),
        .testTarget(name: "ClawdmonKitTests", dependencies: ["ClawdmonKit"]),
    ]
)
