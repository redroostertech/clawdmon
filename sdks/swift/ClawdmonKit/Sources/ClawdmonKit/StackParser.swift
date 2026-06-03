import Foundation

/// Parses Apple backtrace symbol lines (`Thread.callStackSymbols` /
/// `NSException.callStackSymbols`) into Clawdmon frames.
///
/// A line looks like:
///   `4   MyApp   0x0000000104abcd12  $s5MyApp...mangled... + 123`
/// columns: index, binary/image, load address, symbol (+ offset).
///
/// On device these symbols are typically *not* symbolicated to file/line — we
/// keep the demangled/raw symbol as `function` and the image as `module`, and
/// mark frames in the app's own binary as `in_app`. Server-side symbolication
/// is future work.
enum StackParser {
    static func frames(from symbols: [String], appImage: String?) -> [ClawdmonFrame] {
        var out: [ClawdmonFrame] = []
        out.reserveCapacity(symbols.count)
        for line in symbols {
            guard let frame = parseLine(line, appImage: appImage) else { continue }
            out.append(frame)
        }
        // Apple backtraces are innermost-first; the Clawdmon schema wants
        // outermost-first (crash site last), so reverse.
        return out.reversed()
    }

    static func parseLine(_ line: String, appImage: String?) -> ClawdmonFrame? {
        let trimmed = line.trimmingCharacters(in: .whitespaces)
        if trimmed.isEmpty { return nil }
        // Split on runs of whitespace into at most 4 logical columns.
        let parts = trimmed.split(whereSeparator: { $0 == " " || $0 == "\t" })
            .map(String.init)
        guard parts.count >= 4 else {
            // Not a standard backtrace line; keep the whole thing as a symbol.
            return ClawdmonFrame(function: trimmed, in_app: true)
        }
        let module = parts[1]
        // parts[2] is the address; the symbol is everything after it.
        var symbol = parts[3...].joined(separator: " ")
        // Drop the trailing " + <offset>".
        if let range = symbol.range(of: " + ", options: .backwards) {
            symbol = String(symbol[..<range.lowerBound])
        }
        let isApp = appImage.map { module == $0 } ?? false
        return ClawdmonFrame(function: symbol, module: module, in_app: isApp)
    }
}
