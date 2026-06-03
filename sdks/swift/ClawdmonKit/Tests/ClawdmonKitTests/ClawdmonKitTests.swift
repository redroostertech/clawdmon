import XCTest
@testable import ClawdmonKit

final class ClawdmonKitTests: XCTestCase {

    func testStackParserExtractsModuleAndSymbol() {
        let line = "4   ADIO   0x0000000104abcd12  $s4ADIO11ParseConfigC3runyyF + 123"
        let frame = StackParser.parseLine(line, appImage: "ADIO")
        XCTAssertEqual(frame?.module, "ADIO")
        XCTAssertEqual(frame?.in_app, true)
        XCTAssertEqual(frame?.function, "$s4ADIO11ParseConfigC3runyyF")
        XCTAssertNil(frame?.lineno)
    }

    func testStackParserMarksNonAppFramesLibrary() {
        let line = "8   UIKitCore   0x00000001a1b2c3d4  -[UIApplication _run] + 88"
        let frame = StackParser.parseLine(line, appImage: "ADIO")
        XCTAssertEqual(frame?.in_app, false)
        XCTAssertEqual(frame?.module, "UIKitCore")
    }

    func testFramesAreReversedToOutermostFirst() {
        let symbols = [
            "0   ADIO   0x01  crashSite + 1",   // innermost (Apple order)
            "1   ADIO   0x02  caller + 1",
            "2   ADIO   0x03  main + 1",        // outermost
        ]
        let frames = StackParser.frames(from: symbols, appImage: "ADIO")
        // Schema wants outermost-first / crash site last.
        XCTAssertEqual(frames.first?.function, "main")
        XCTAssertEqual(frames.last?.function, "crashSite")
    }

    func testEventEncodesWithSchemaFieldNames() throws {
        let event = ClawdmonEvent(
            exception_type: "NSRangeException",
            message: "index out of bounds",
            frames: [ClawdmonFrame(function: "f", module: "ADIO", in_app: true)],
            release: "ADIO@1.0.0",
            commit: "abc1234",
            runtime: "iOS 17.0",
            environment: "production",
            server_name: "iPhone",
            timestamp: "2026-06-03T00:00:00Z",
            breadcrumbs: [],
            sdk_version: "1.0.0"
        )
        let data = try JSONEncoder().encode(event)
        let json = try JSONSerialization.jsonObject(with: data) as! [String: Any]
        // Field names must match clawdmon.schema.ErrorEvent exactly.
        XCTAssertEqual(json["exception_type"] as? String, "NSRangeException")
        XCTAssertEqual(json["source"] as? String, "native")
        XCTAssertEqual(json["language"] as? String, "swift")
        XCTAssertNotNil(json["frames"])
        XCTAssertEqual(json["sdk_name"] as? String, "clawdmon-apple")
    }

    func testStartParsesDSNIntoIngestEndpoint() {
        let client = Clawdmon.start(dsn: "http://localhost:5305",
                                    release: "t@1", installHandlers: false)
        XCTAssertNotNil(client)
        XCTAssertNotNil(Clawdmon.shared)
    }
}
