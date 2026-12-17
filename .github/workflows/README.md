# GitHub Actions workflows

Created 2026-12-16.

**Purpose:** continuous integration. Workflows here build and test and use no secrets. The one exception to
read-only access is `firmware.yml`'s `deploy` job, which publishes the firmware installer page to GitHub Pages from
`main` of the public repository.

| File | What it does |
|---|---|
| `firmware.yml` | MuseDive HID firmware (`Firmware/musedive-hid/`): builds the ESP32-S3, C3, C6 and ESP32 images in the `espressif/idf:v6.0.3` container pinned by digest, runs the host tests and the installer page's tests, checks the vendored ESP Web Tools against npm, assembles the installer site, keeps the images and the site as artifacts for 14 days, and on `main` of the public repository publishes the site to GitHub Pages. CI builds carry the commit in their version (`0.1.0+g<sha>`). Runs on pull requests and on pushes to `main` that touch that folder, this file or the root `LICENSE` / `NOTICE`, and by hand |
| `build-unsigned-ipa.yml` | Manual (`workflow_dispatch`) unsigned Release `.ipa` build on a pinned macOS runner (`xcode-27` by default, selectable among pinned candidates; `CODE_SIGNING_ALLOWED=NO`). Enumerates installed `/Applications/Xcode*.app` bundles to select one with an iOS 27+ SDK (logging `xcode-select -p` and `xcodebuild -showsdks`, failing clearly if absent), keeps `slim`/`full` runs in separate concurrency groups, and when `slim` is `true` (default) strips `AdvPilotWidgets.appex` before zipping `Payload/AdvPilot.app` while verifying `AgentFlickKeyboard.appex` is embedded |

Actions are pinned by full commit SHA (the tag is in the comment beside it), and checkouts keep no credentials.
