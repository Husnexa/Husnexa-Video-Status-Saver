# Developer guide

The Android version of Husnexa Media Downloader. Shown as **Husnexa** under the app icon and
as **Husnexa: Video & Status Saver** in the app and store listing. It runs the desktop app's Python engine
(`downloader.py` on top of yt-dlp) on the phone, with a mobile UI in a WebView.

## How it fits together

| Part | Where | What it does |
|---|---|---|
| Mobile UI | `app/src/main/assets/www/` | `index.html`, `app.css`, `app.js` — the screens. Calls `window.pywebview.api.*` like the desktop page did. |
| Bridge | `assets/www/android_bridge.js` + `MainActivity.kt` | Turns those calls into Kotlin calls. Kotlin answers phone things itself (clipboard, files, sign-in, updates, WhatsApp statuses) and passes the rest to Python. |
| Engine | `app/src/main/assets/py/` | `bridge_main.py` (JSON over stdin/stdout), `android_api.py` (the desktop API, Android edition), `downloader.py`, `download_queue.py`, `husnexa_extractors.py` (Snapchat). |
| Python, yt-dlp, FFmpeg, QuickJS | [youtubedl-android](https://github.com/JunkFood02/youtubedl-android) | Shipped as native libraries; `Engine.kt` starts Python with them. |
| Slim bundles | `app/src/main/jniLibs/` | Smaller copies of the Python/FFmpeg bundles, made by `tools/slim_native.py`. |

Kotlin files: `Engine.kt` (runs Python), `DownloadService.kt` (notification while downloading),
`StatusSaver.kt` (WhatsApp statuses), `SignIn.kt` + `LoginActivity.kt` (in-app sign-in),
`AppUpdater.kt` (self-update from GitHub), `Diagnostics.kt` (problem report), `SystemBars.kt`.

## Build

Needs JDK 17 and the Android SDK (`local.properties` → `sdk.dir`).

```powershell
.\gradlew.bat assembleGithubRelease    # APK to share directly (updates itself)
.\gradlew.bat assemblePlayRelease      # Play Store build (no self-update)
.\gradlew.bat assembleGithubRelease "-Phx.abi=x86_64"  # for the PC emulator (keep the quotes in PowerShell)
```

Output: `app/build/outputs/apk/<flavor>/release/`.

Two flavors:
- **github** — self-updates from the Releases of `UPDATE_REPO` (set in `app/build.gradle.kts`),
  and asks for the "install apps" permission.
- **play** — no self-update and no install permission (Play Store rules).

## Test

```powershell
python -m pip install yt-dlp
python tests/test_engine.py          # offline: quality, converting, file names, queue, links
python tests/test_engine.py --live   # + real Snapchat pages
```

The conversion checks need `ffmpeg` on the PATH (or its path in `HX_FFMPEG`); without it they are skipped.
Run the tests after any change to `assets/py/` and after updating yt-dlp.

## Release (self-update)

1. Raise `versionCode` and `versionName` in `app/build.gradle.kts`.
2. `.\gradlew.bat assembleGithubRelease`
3. Rename the APK to exactly `Husnexa-Video-Status-Saver.apk` (the QR code and the README
   download button link to `releases/latest/download/Husnexa-Video-Status-Saver.apk`).
4. On GitHub: **Releases → Draft a new release**, tag `vX.Y.Z` (higher than the last one),
   attach the APK, publish. Installed apps offer the update the next time they open.
   From the command line: `gh release create vX.Y.Z Husnexa-Video-Status-Saver.apk --title ... --notes ...`

**Signing:** every public release so far is signed with the *debug* key of the PC it was built on
(`~/.android/debug.keystore`). Android installs an update only when it is signed with the same key,
so keep a backup of that file, never commit it, and build releases only with it. The build prints
"Signing key: same as the public releases" or a warning when the key is another one.
Google Play does not accept the debug key: a Play Store version needs its own.

## Yearly upkeep checklist

- [ ] **Target the newest Android.** Google Play requires a recent `targetSdk` every year
      (usually by August). Raise `compileSdk`/`targetSdk`, read that Android version's
      behaviour changes, build, and test on an emulator with the new version.
- [ ] **Update youtubedl-android** (`app/build.gradle.kts`), then re-run
      `python tools/slim_native.py <library.aar> <ffmpeg.aar> arm64-v8a x86_64` and the tests.
      The script warns about libraries that are not ready for 16 KB-page phones.
- [ ] **Update AndroidX / Gradle / Kotlin** versions.
- [ ] **Sync with the desktop app.** `assets/py/downloader.py` started as a copy of the desktop
      one and now has Android fixes (full-quality format choice, no-watermark filter, MKV,
      per-site folders, Snapchat). Port fixes between the two in both directions.

yt-dlp itself updates on the phone automatically (Settings → Updates), so most site changes are
fixed without a new app release.

## Known limits

- Three FFmpeg helper libraries (`libwebp`, `libwebpmux`, `libsharpyuv`) from youtubedl-android
  are not 16 KB-page aligned yet. On a phone running with 16 KB pages FFmpeg may fail to start
  (merging and MP3 conversion). Fix: a youtubedl-android release that rebuilds them.
- Snapchat uses our own extractor (`husnexa_extractors.py`), with yt-dlp's as a fallback. If
  Snapchat changes its pages, `python tests/test_engine.py --live` shows it. On the phone Snapchat
  serves its pages to browsers only, so the engine asks `PageReader.kt` to open them in WebView;
  a very old WebView is refused.
- Google/YouTube block sign-in inside apps, so YouTube sign-in still needs a `cookies.txt`.
- WhatsApp statuses: only ones already viewed in WhatsApp, for 24 hours.
