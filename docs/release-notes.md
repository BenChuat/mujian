**幕间 1.0 Beta 2** 让你用 PDF 保留公式排版，用 PPTX 保留讲稿。试讲两遍就能看到哪一页多花了时间，正式演讲时还能在手机上看进度。

[免登录试讲](https://ppt.benchuat.cn:9696/guide#practice-guide) · [Android 官网下载](https://ppt.benchuat.cn:9696/app) · [从 Beta 1 升级](https://github.com/BenChuat/mujian/blob/v1.0.0-beta.2/src/standalone/README.md#从-beta-1-升级) · [English](https://github.com/BenChuat/mujian/blob/v1.0.0-beta.2/docs/README.en.md)

## 选择下载

| 使用场景 | 下载入口 |
| --- | --- |
| 在 NAS 或 Linux 上部署 | [Beta 2 自托管包](https://github.com/BenChuat/mujian/releases/download/v1.0.0-beta.2/mujian-selfhost-1.0.0-beta.2.zip) · 包含网页、转换器、Compose 和安装向导 |
| 开发或审阅代码 | [Beta 2 完整源码](https://github.com/BenChuat/mujian/releases/download/v1.0.0-beta.2/mujian-source-1.0.0-beta.2.zip) · 包含 Android 2.2.0 源码、测试和文档 |
| 用安卓手机控制放映 | [从幕间官网下载最新版 APK](https://ppt.benchuat.cn:9696/app) · Android 8.0 及以上 |
| 接入已有平台 | [SDK v1](https://github.com/BenChuat/mujian/releases/download/v1.0.0-beta.2/mujian-sdk-v1.zip) · Python、浏览器助手、OpenAPI 和示例 |
| 在自建站开启离线导出 | [Windows x64 运行时模板](https://github.com/BenChuat/mujian/releases/download/v1.0.0-beta.2/windows-x64.zip) · 供服务器打包个人离线演示，不含文稿 |

Android 安装和更新只通过幕间官网提供。已安装的用户可在 App 内点「我的 → 检查更新」。使用自建站时，请将服务端升级到 Beta 2，再用 Android 2.2.0 或更新版体验三项新功能。

## 这次更新了什么

**双文件放映**

从同一版 PPTX 按原顺序导出 PDF，上传时一起选择两份文件。大屏显示 PDF，演讲者按页看到 PPTX 备注。每页只导出一张幻灯片，隐藏页可以全部保留或全部跳过。两份文件合计最多 250 MB。幕间会校验页数，请在预览时核对页序。PDF 画面为静态，不播放动画、视频和音频。

**排练对比**

再练一次，比较上一轮的逐页用时。也可以在个人库中选同一版本的历史记录作为参照，点页码回看讲稿。跳过的页面单独标记，两次都计时的页面才计入差值。

**演讲节奏提示**

在讲稿上方设置总时长，选择均分、按历史排练比例分配或逐页调整。提示条显示本页剩余时间、整体进度和总剩余时间。临近时限变为琥珀色，超时转红。只有演讲者能看到提示。个人库按文稿版本同步计划，公共作品、临时稿和示例只在本次生效。

![练习时在同一屏查看幻灯片、讲稿和节奏提示](https://raw.githubusercontent.com/BenChuat/mujian/v1.0.0-beta.2/docs/practice/practice-desktop.png)

## 安装与升级

- **首次安装**　解压自托管包，进入含 `compose.yaml` 的目录，执行 `sh standalone/setup.sh`。完整源码包先进入 `src/`。首次构建需联网，安装向导默认位于 `http://127.0.0.1:18280`，手机远程访问需配置 HTTPS 和 WebSocket。
- **已有站点**　等待放映和转换结束，先备份，再保留原 Compose 项目名、数据卷和部署设置。若固定了 `MUJIAN_TAG`，请将其改为 `1.0.0-beta.2`。按[升级步骤](https://github.com/BenChuat/mujian/blob/v1.0.0-beta.2/src/standalone/README.md#从-beta-1-升级)更新三个服务，运行 `sh standalone/check.sh`。升级后请检查旧文稿、讲稿和历史记录。
- **校验下载**　[SHA256SUMS](https://github.com/BenChuat/mujian/releases/download/v1.0.0-beta.2/SHA256SUMS) 覆盖本次上传的四份 ZIP 和 `RELEASE_NOTES.md`。下载整套附件后可执行 `sha256sum -c SHA256SUMS`。官网 APK 使用下载页给出的校验值。

[完整变更](https://github.com/BenChuat/mujian/compare/v1.0.0-beta.1...v1.0.0-beta.2) · [部署指南](https://github.com/BenChuat/mujian/blob/v1.0.0-beta.2/src/standalone/README.md) · [SDK 文档](https://github.com/BenChuat/mujian/blob/v1.0.0-beta.2/src/sdk/README.md) · [反馈问题](https://github.com/BenChuat/mujian/issues/new/choose)

由 **benchuat** 维护，原始来源为[幕间官网](https://ppt.benchuat.cn:9696/)。非商业使用免费，商业使用须另获书面许可。对外发布修改版或提供修改后的在线服务须按[许可条款](https://github.com/BenChuat/mujian/blob/v1.0.0-beta.2/LICENSE)公开对应源码、保留署名和来源并说明改动。[第三方声明](https://github.com/BenChuat/mujian/blob/v1.0.0-beta.2/src/THIRD_PARTY_NOTICES.md)
