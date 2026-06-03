# iOS / Apple support

Clawdmon captures crashes and errors from your iOS/iPadOS/macOS apps two ways:

1. **ClawdmonKit** — a Swift Package you embed in the app (live capture; works
   on **simulator and device**).
2. **`.ips` ingest** — feed Apple crash reports from un-instrumented builds
   (`~/Library/Logs/DiagnosticReports`, or a device's Settings → Privacy →
   Analytics Data) straight into Clawdmon.

## 1. ClawdmonKit (embed in your app)

Add the package (local path or git), then instrument at launch:

```swift
import ClawdmonKit

@main
struct ADIOApp: App {
    init() {
        Clawdmon.start(
            dsn: "http://localhost:5305",     // SIMULATOR: localhost reaches your Mac
            release: "ADIO@1.4.0",
            commit: "abc1234",                // links the crash to exact source
            environment: "debug"
        )
    }
    var body: some Scene { WindowGroup { ContentView() } }
}
```

Capture handled errors and leave breadcrumbs:

```swift
do { try decoder.decode(...) }
catch { Clawdmon.capture(error) }

Clawdmon.addBreadcrumb("tapped Sync", category: "ui")
```

What it captures: uncaught `NSException`s and anything you pass to
`Clawdmon.capture(_:)` (both reliable). Fatal signals (SIGSEGV/SIGABRT/…) are
**opt-in** via `captureSignals: true` — see the caveat. Crash-time events are
written to disk and **flushed to the server on the next launch** (a crashing
process can't finish a network call), so you don't lose device crashes.

### Simulator vs. device — the part that trips people up

| | DSN | Why |
|---|---|---|
| **Simulator** | `http://localhost:5305` | The simulator shares your Mac's network; `localhost` is the Mac. |
| **Physical device** | `http://<your-Mac-LAN-IP>:5305` | The device must reach your Mac over Wi-Fi. Find the IP with `ipconfig getifaddr en0`. Both must be on the same network. |

**Device also needs an ATS exception** for cleartext HTTP during local dev. In
`Info.plist`:

```xml
<key>NSAppTransportSecurity</key>
<dict>
  <key>NSAllowsLocalNetworking</key><true/>
</dict>
```

Run the ingest server bound so the device can reach it:

```bash
CLAWDMON_HOST=0.0.0.0 clawdmon serve --port 5305 --llm-backend claude_code
```
(The server defaults to `127.0.0.1`; use `0.0.0.0` only on a trusted dev network.)

> **Symbolication caveat:** on a release/device build, backtrace symbols are
> addresses, not `file:line`. ClawdmonKit sends the raw/demangled symbols and
> marks app frames `in_app`; mapping to source needs your dSYM. For the richest
> diagnosis, ship debug builds (symbols present) or symbolicate before ingest.
> Server-side dSYM symbolication is on the roadmap.

> **Fatal-signal caveat:** signal handlers run in a restricted,
> non-async-signal-safe context, so signal capture is **off by default**. Enable
> it with `Clawdmon.start(..., captureSignals: true)`. When on, the handler does
> only an async-signal-safe `write(2)` of the signal number to a marker file and
> re-raises (so the OS still writes its native `.ips`); the marker becomes an
> event on the next launch. Native frames for signal crashes come from that OS
> `.ips` (ingest it with `--source ios`). Managed `NSException`s and
> `Clawdmon.capture(_:)` remain the reliable, full-fidelity paths.

## 2. Ingest an `.ips` crash report (no SDK)

```bash
# From the simulator or a synced device crash log:
clawdmon diagnose ~/Library/Logs/DiagnosticReports/ADIO-2026-06-03-120000.ips \
  --source ios --llm-backend claude_code
```

Clawdmon parses the `.ips` (header line + JSON body), maps each frame's
`imageIndex` to its binary, marks app frames `in_app`, and produces the same
diagnosed markdown report as any other source.

## The package

ClawdmonKit lives in its own repo: **https://github.com/redroostertech/ClawdmonKit**
(SPM: `.package(url: "...ClawdmonKit.git", from: "1.0.0")`). To hack on it:

```bash
git clone https://github.com/redroostertech/ClawdmonKit.git
cd ClawdmonKit
swift build && swift test     # builds for macOS; the iOS slice compiles in Xcode
```
