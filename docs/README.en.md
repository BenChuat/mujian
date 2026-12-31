<picture>
  <source media="(max-width: 600px)" srcset="showcase/mujian-en-mobile.webp">
  <img width="100%" src="showcase/mujian-en.webp" alt="Mujian · Your phone. Your stage. A full-screen slide on a computer and private speaker notes on a phone.">
</picture>

<p align="center">
  <a href="https://ppt.benchuat.cn:9696/guide#practice-guide"><strong>Demo</strong></a>&nbsp;&nbsp;·&nbsp;&nbsp;<a href="https://ppt.benchuat.cn:9696/app"><strong>Android&nbsp;APK</strong></a>&nbsp;&nbsp;·&nbsp;&nbsp;<a href="../src/standalone/README.md"><strong>Self-host</strong></a>
  <br>
  <a href="#downloads">Downloads</a>&nbsp;&nbsp;·&nbsp;&nbsp;<a href="../src/sdk/README.md">SDK</a>&nbsp;&nbsp;·&nbsp;&nbsp;<a href="../README.md">简体中文</a>
</p>

**Mujian (幕间)** turns your phone into a slide remote and a teleprompter. Present PPTX, PPT or PDF files in a browser while you read speaker notes, preview the next slide and draw on the screen. Use two browsers or the native Android app.

[Try a three-slide rehearsal](https://ppt.benchuat.cn:9696/guide#practice-guide) with no account or upload. Select **用示例练习** on the Chinese-language demo site.

## Keep your notes private

<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="showcase/remote-still.webp">
  <img width="100%" src="showcase/remote.webp" alt="The presenter advances a slide, switches to mirror mode, circles the autumn tree on both screens, undoes the mark and returns to the notes.">
</picture>

- **Start at the computer.** Open a deck, start presenting, scan the QR code or copy the pairing link, then enter the PIN shown on the display. You can also open a second presenter window on the same computer.
- **Start on your phone.** Send the one-time display link to the computer. On a shared PC, open the [receiver](https://ppt.benchuat.cn:9696/tv) and type the eight-digit code from your phone. No personal sign-in is needed on the projector.
- **Point, draw or zoom.** Switch to the mirrored slide, press and drag for a fading laser trail, or draw a line and erase it from either device. Hide the projected image while you keep reading.
- **Present without Internet.** Export a [Windows offline package](../src/windows/README.md) for your deck ahead of time. Launch it on a Windows x64 PC and pair your phone over a reachable local network or hotspot.

## Keep the layout and your speaker notes

For complex equations or custom fonts, export your PPTX to PDF and select both files together on the web or Android. Mujian displays the PDF and reads the speaker notes from the matching PPTX.

Export one slide per page, in order. Include all hidden slides or skip them all. Mujian checks the page count. Preview the slides to check their order. The combined upload limit is 250 MB. PDF slides are static and cannot play animations, audio or video.

## Which slide took too long?

![The private pacing bar above the notes shows time left on this slide, progress against plan and total time remaining](practice/practice-desktop.png)

1. **Plan a ten-minute talk.** Set a total time above the notes. Divide it evenly, use the proportions from a saved run or give a key slide extra time.
2. **Follow the private cue.** The bar turns amber as the slide limit approaches and red at the limit. Revisiting a slide adds to its time. The audience never sees the cue.
3. **Compare two runs.** Rehearse again or pick a saved run from the same deck version. The recap compares only slides timed in both runs. Tap any slide to revisit its notes.

<p align="center">
  <img width="23%" src="../src/static/intro/files.png" alt="Choose a deck on a phone">
  <img width="23%" src="android-v2/remote.png" alt="Android remote with speaker notes and a preview of the next slide">
  <img width="22%" src="practice/practice-phone.png" alt="Rehearse with a private pacing bar on Android">
  <img width="22%" src="practice/practice-recap.png" alt="Compare the time spent on each slide with the previous run">
</p>

Your personal library keeps a pacing plan for each deck version across the web and Android. Saving the run is optional. Plans on public, temporary and demo decks last only for the session.

## Self-host on a NAS or Linux server

**Deploy [the main branch](https://github.com/BenChuat/mujian/archive/refs/heads/main.zip) for paired files, rehearsal comparisons and pacing plans.** The original Beta 1 bundle predates these features. Extract the source or clone the repository and run the commands below from the repository root. Use Docker Engine 25+ with Linux containers and Compose v2.24+. The first build needs Internet access.

```sh
cd src
sh standalone/setup.sh
```

1. Open [local setup](http://127.0.0.1:18280/setup) and enter the one-time code printed in the terminal. Set the site name, canonical URL, admin email and password.
2. For phone access, use a trusted HTTPS domain with WebSocket forwarding to the local web service on port `18280`. Keep the NAS administration interface private.
3. In the Android app, choose your own server and scan the site QR code at `/app/connect` or type its URL. Check the domain before signing in. Accounts, files and records stay separate across servers.

[Deployment guide](../src/standalone/README.md) · [Reverse proxy example](../src/standalone/nginx.conf.example) · [Download configuration](../src/packages/README.md) · [Architecture](architecture.md)

### For teams and developers

- **Run a shared library.** Set user quotas, manage deck versions, review public submissions and check login activity. Authors decide whether to share speaker notes. Guests can present [public decks](https://ppt.benchuat.cn:9696/gallery) with a phone. Downloading the public copy requires sign-in. Public presentations create no personal history.
- **Integrate your platform.** The [SDK](../src/sdk/README.md) accepts original files or slide images with notes. Each app has its own space. Linking an account and copying a deck to a personal library are separate actions. See the [meeting platform example](paper-integration.md).

## Downloads

The latest features are on **main**. The [Beta 1 release notes](https://github.com/BenChuat/mujian/releases/tag/v1.0.0-beta.1) and [SHA-256 checksums](https://github.com/BenChuat/mujian/releases/download/v1.0.0-beta.1/SHA256SUMS) cover the original release assets.

| Download | Use |
| --- | --- |
| [Latest Android APK](https://ppt.benchuat.cn:9696/app) | Get the app from the official site. Requires Android 8.0 or later |
| [Latest source ZIP](https://github.com/BenChuat/mujian/archive/refs/heads/main.zip) | Web and Android source from main. Open `src` to deploy the service |
| [Beta 1 self-host bundle](https://github.com/BenChuat/mujian/releases/download/v1.0.0-beta.1/mujian-selfhost-1.0.0-beta.1.zip) | Extract and run the setup script from the directory containing `compose.yaml` |
| [Beta 1 source](https://github.com/BenChuat/mujian/releases/download/v1.0.0-beta.1/mujian-source-1.0.0-beta.1.zip) | Web, conversion, mobile, offline host, SDK, tests and documentation |
| [SDK v1](https://github.com/BenChuat/mujian/releases/download/v1.0.0-beta.1/mujian-sdk-v1.zip) | Python client, browser helper, OpenAPI and working example |
| [Windows x64 template](https://github.com/BenChuat/mujian/releases/download/v1.0.0-beta.1/windows-x64.zip) | Server-side template for building offline packages. Contains no deck |

Android updates ship independently on the official site. In the app, open **我的 → 检查更新** to check for updates. GitHub checksums cover only the attachments for that release.

## Contribute

[Join the discussion](https://github.com/BenChuat/mujian/discussions) for usage and deployment questions. [Report a problem or suggest a feature](https://github.com/BenChuat/mujian/issues/new/choose) using synthetic slides. Report sensitive issues [privately](../.github/SECURITY.md). Read the [development guide](../.github/CONTRIBUTING.md) and [contributor agreement](CONTRIBUTOR_AGREEMENT.md) before submitting changes. Contributions to the main project require explicit rights for future commercial relicensing.

[Source guide](../src/README.md) · [Documentation](README.md) · [Release preparation](releasing.md) · [Build Android](../src/android/README.md) · [Build the Windows runtime](../src/windows/README.md)

## License and attribution

Mujian is **source-available for free non-commercial use**. Commercial use requires a separate written license. If you distribute a modified build or provide a modified online service to others, publish its complete corresponding source under the same software terms, credit the original project and identify your changes. Private changes for your own use need no publication. Independent applications that only call the public API or use the unmodified SDK can keep their own business code private.

The [Chinese license](../LICENSE) governs. See [use cases and commercial licensing](licensing.md), [brand guidance](BRAND.md), [documentation and sample terms](../src/NOTICE) and [third-party notices](../src/THIRD_PARTY_NOTICES.md).

**Mujian (幕间)** was created by **benchuat**. [Original project website](https://ppt.benchuat.cn:9696/).
