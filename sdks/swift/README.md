# ClawdmonKit (Apple SDK)

The Swift/Apple capture SDK now lives in its own repository so apps can depend
on it via Swift Package Manager with a pinned version:

**https://github.com/redroostertech/ClawdmonKit**

```swift
.package(url: "https://github.com/redroostertech/ClawdmonKit.git", from: "1.0.0")
```

See that repo's README and `docs/IOS.md` here for setup (simulator vs device,
ATS, `.ips` ingest, symbolication). The `ios` plugin in `clawdmon init`
references this URL when wiring an Xcode/SwiftPM project.
