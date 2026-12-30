<picture>
  <source media="(max-width: 600px)" srcset="docs/showcase/mujian-zh-mobile.webp">
  <img width="100%" src="docs/showcase/mujian-zh.webp" alt="幕间 Mujian · 大屏放映，手机看稿。电脑展示《森林的语言》，手机显示该页讲稿和下一页预览。">
</picture>

<p align="center">
  <a href="https://ppt.benchuat.cn:9696/guide#practice-guide"><strong>免登录试讲</strong></a>&nbsp;&nbsp;·&nbsp;&nbsp;<a href="https://github.com/BenChuat/mujian/releases/download/v1.0.0-beta.1/Mujian-2.1.0.apk"><strong>安卓下载</strong></a>&nbsp;&nbsp;·&nbsp;&nbsp;<a href="standalone/README.md"><strong>NAS&nbsp;部署</strong></a>
  <br>
  <a href="https://github.com/BenChuat/mujian/releases/tag/v1.0.0-beta.1">全部下载</a>&nbsp;&nbsp;·&nbsp;&nbsp;<a href="sdk/README.md">接入&nbsp;SDK</a>&nbsp;&nbsp;·&nbsp;&nbsp;<a href="README.en.md">English</a>
</p>

**幕间（Mujian）** 把手机变成 PPT 翻页器和提词器。电脑浏览器放映 PPTX、PPT 或 PDF，手机查看讲稿、预览下一页、圈画重点。两端都可以用浏览器，也可以在 Android 上使用原生客户端。

第一次来？打开[使用指南](https://ppt.benchuat.cn:9696/guide#practice-guide)，点 **「用示例练习」**。只用一台设备，就能拿《森林的语言》试讲三页，无需注册或上传文件。

## 两块屏幕，同步演示

<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/showcase/remote-still.webp">
  <img width="100%" src="docs/showcase/remote.webp" alt="双端演示。用手机翻到第二页，讲稿随之切换。切到同步画面，圈出秋天的树，在两端看到批注，再撤销并翻到第三页。">
</picture>

**从电脑开始。** 选择文稿，点击「放映」。手机扫码后，输入大屏新出现的配对码。不能扫码时可以复制配对链接。同一台电脑连接投影仪时，也能另开演讲者窗口。

**从手机开始。** 选稿后把一次性链接发给电脑，或者在公共电脑打开[接收放映](https://ppt.benchuat.cn:9696/tv)，输入手机上的 8 位放映码。电脑端无需登录个人账号。

**讲到重点时。** 切到「同步画面」，长按拖动激光笔，光迹会逐渐消退。手机画出的笔迹可以在电脑上擦除，也能双指放大、拖动局部。临时隐藏大屏时，手机仍能看稿。

**现场没有公网。** 提前从个人文件库导出[带文稿的 Windows 离线包](windows/README.md)。现场解压启动，手机和电脑连到可互通的局域网或热点，再扫码控制。

## 哪一页讲得太久？

![练习模式在同一个窗口显示幻灯片、讲稿、缩略图和计时器](docs/practice/practice-desktop.png)

调整讲稿字号和分屏比例，打开计时器，按自己的节奏试讲。回到同一页会累计用时。结束后点耗时最长的一页，直接回到对应讲稿。只想试一遍，也可以不保存记录。

<p align="center">
  <img width="23%" src="static/intro/files.png" alt="手机挑选演示文稿">
  <img width="23%" src="docs/android-v2/remote.png" alt="Android 演讲者视图，显示本页、下一页和自动滚动的讲稿">
  <img width="23%" src="static/intro/presenter.png" alt="在手机画面上直接批注">
  <img width="23%" src="docs/practice/practice-recap.png" alt="逐页查看用时并返回讲稿">
</p>

> PPT 转换依赖 LibreOffice、PDFium 和服务器字体。复杂公式、动画、媒体的显示可能与 PowerPoint 有差异，正式演讲前请预览，必要时准备一份 PDF。

## 把幕间部署到自己的 NAS

[下载自托管包](https://github.com/BenChuat/mujian/releases/download/v1.0.0-beta.1/mujian-selfhost-1.0.0-beta.1.zip)并解压。在含 `compose.yaml` 的目录执行以下命令。需要支持 Linux 容器的 Docker Engine 25+ 和 Compose v2.24+，首次构建需要联网。

```sh
sh standalone/setup.sh
```

1. 打开[本机安装页](http://127.0.0.1:18280/setup)，输入终端显示的一次性安装码，设置站名、网址、管理员邮箱和密码。
2. 在 NAS 上配置可信 HTTPS 域名和支持 WebSocket 的反向代理，转发到本机 `18280` 端口。手机使用站点域名访问。
3. 在 Android 客户端选择「自建站」，扫描站点连接码或填写网址。不同站点的账号、文稿和记录彼此独立。

[完整部署指南](standalone/README.md) · [反向代理示例](standalone/nginx.conf.example) · [安装包配置](packages/README.md) · [系统结构](docs/architecture.md)

<details>
<summary><strong>查看安装向导和手机连接界面</strong></summary>

![在自己的服务器设置首个管理员和站点功能](docs/images/installation.png)

<p align="center">
  <img width="23%" src="docs/images/android-servers.png" alt="选择官方站、自建站或离线练习">
  <img width="69%" src="docs/images/server-connect.png" alt="自建站提供的手机连接码和站点信息">
</p>

连接码只包含站点地址。确认域名后再登录。它不能代替账号验证或放映配对码。

</details>

### 给团队和开发者

- **管理资料**　文件库支持版本管理和容量配额。管理员可以查看机器负载、用户活跃情况和登录记录，审核作品与用户头像。
- **分享作品**　作者决定是否公开讲稿。[公共作品](https://ppt.benchuat.cn:9696/gallery)允许游客直接放映、连接手机。下载公开版本需要登录，公共放映不保存个人记录。
- **接入已有网站**　用 [SDK](sdk/README.md) 给组会、教学或汇报平台加上「开始演示」。支持原始文件或逐页图片与讲稿。应用空间独立，绑定后才可按权限保存到个人库。[查看组会接入示例](docs/paper-integration.md)

## 下载 Beta 1

服务端 **1.0.0-beta.1** · Android **2.1.0** · SDK **v1**　[版本说明](https://github.com/BenChuat/mujian/releases/tag/v1.0.0-beta.1) · [SHA-256 校验清单](https://github.com/BenChuat/mujian/releases/download/v1.0.0-beta.1/SHA256SUMS)

| 使用场景 | 下载 | 说明 |
| --- | --- | --- |
| 手机直接安装 | [Android APK](https://github.com/BenChuat/mujian/releases/download/v1.0.0-beta.1/Mujian-2.1.0.apk) | Android 8.0 及以上，支持自建站 |
| NAS 或 Linux 部署 | [自托管 ZIP](https://github.com/BenChuat/mujian/releases/download/v1.0.0-beta.1/mujian-selfhost-1.0.0-beta.1.zip) | 服务源码、Docker Compose 和安装向导 |
| 开发和修改 | [完整源码](https://github.com/BenChuat/mujian/releases/download/v1.0.0-beta.1/mujian-source-1.0.0-beta.1.zip) | Web、转换、移动端、离线端、SDK、文档和测试 |
| 其他平台接入 | [SDK v1](https://github.com/BenChuat/mujian/releases/download/v1.0.0-beta.1/mujian-sdk-v1.zip) | Python、浏览器助手、OpenAPI 与可运行示例 |
| 站点提供手机端下载 | [Android 分发包](https://github.com/BenChuat/mujian/releases/download/v1.0.0-beta.1/mujian-android-2.1.0.zip) | 含正式 APK 和版本清单 |
| 站点提供离线导出 | [Windows x64 模板](https://github.com/BenChuat/mujian/releases/download/v1.0.0-beta.1/windows-x64.zip) | 供服务器生成个人离线包，模板本身不含文稿 |

## 参与开发

使用和部署问题可以在[讨论区](https://github.com/BenChuat/mujian/discussions)交流。欢迎用合成文稿[反馈问题或建议功能](https://github.com/BenChuat/mujian/issues/new/choose)。涉及账号权限、私有讲稿或密钥的问题，请按[安全反馈指南](SECURITY.md)私下报告。

[开发与测试](CONTRIBUTING.md) · [本地打包](docs/releasing.md) · [贡献许可](CONTRIBUTOR_AGREEMENT.md) · [Android 构建](android/README.md) · [Windows 构建](windows/README.md)

## 许可与署名

**非商业使用免费，商业使用须另获书面授权。** 对外发布修改版或向他人提供修改后的在线服务，须按相同软件条款公开对应的完整源码，保留署名与来源并标明改动。仅供本人私用的修改无需公开。只调用公开接口或使用原版 SDK 的独立业务无需公开其独立代码。

[幕间非商业源码许可 1.0](LICENSE) · [使用场景与商业授权](docs/licensing.md) · [品牌规则](BRAND.md) · [文档与示例许可](NOTICE) · [第三方声明](THIRD_PARTY_NOTICES.md)

**幕间 Mujian** 由 **benchuat** 发起，原始来源为[幕间官网](https://ppt.benchuat.cn:9696/)。
