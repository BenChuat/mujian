# 幕间 Mujian · 1.0 Beta 1

**让大屏放映，把讲稿留在手上。** 用手机控制电脑浏览器里的 PPTX、PPT 和 PDF，或者用一台设备对着讲稿排练，找出最耗时的一页。

服务端 **1.0.0-beta.1** · Android **2.1.0** · SDK **v1**

[免登录试讲](https://ppt.benchuat.cn:9696/guide#practice-guide) · [快速部署](https://github.com/BenChuat/mujian/blob/v1.0.0-beta.1/standalone/README.md) · [接入已有平台](https://github.com/BenChuat/mujian/blob/v1.0.0-beta.1/sdk/README.md) · [English](https://github.com/BenChuat/mujian/blob/v1.0.0-beta.1/README.en.md)

## 选择下载

| 使用目的 | 发行附件 |
| --- | --- |
| 在手机上安装控制器 | [Android APK](https://github.com/BenChuat/mujian/releases/download/v1.0.0-beta.1/Mujian-2.1.0.apk) · Android 8.0 及以上 |
| 在 Linux 或 NAS 上自建站点 | [自托管 ZIP](https://github.com/BenChuat/mujian/releases/download/v1.0.0-beta.1/mujian-selfhost-1.0.0-beta.1.zip) · 含安装向导与 Compose |
| 研究或二次开发 | [对应版本完整源码](https://github.com/BenChuat/mujian/releases/download/v1.0.0-beta.1/mujian-source-1.0.0-beta.1.zip) · 含客户端、服务端和测试 |
| 在已有网站里加入放映 | [SDK v1](https://github.com/BenChuat/mujian/releases/download/v1.0.0-beta.1/mujian-sdk-v1.zip) · Python、浏览器助手、OpenAPI 和示例 |
| 在自建站提供 APK 下载 | [Android 分发包](https://github.com/BenChuat/mujian/releases/download/v1.0.0-beta.1/mujian-android-2.1.0.zip) · 安装包与版本清单 |
| 在自建站开启 Windows 离线导出 | [Windows x64 运行时模板](https://github.com/BenChuat/mujian/releases/download/v1.0.0-beta.1/windows-x64.zip) · 供站点使用，不含演示内容 |

下载后用 [SHA256SUMS](https://github.com/BenChuat/mujian/releases/download/v1.0.0-beta.1/SHA256SUMS) 核对相应附件的 SHA-256。下载整套发行附件后，可在 Linux 上运行 `sha256sum -c SHA256SUMS`。清单仅覆盖项目发布的附件，不包括 GitHub 自动打包的归档。

## 从这里开始

- **在电脑上打开演示**，手机扫码并输入屏幕上的配对码。也可从手机选稿，由公共电脑打开[接收放映](https://ppt.benchuat.cn:9696/tv)，输入 8 位放映码。
- **切换到同步画面**，用激光笔、画笔、橡皮或缩放。两端共享笔迹。练习时可在同一块屏幕上看幻灯片和讲稿，结束后逐页回看用时。
- **自建站点**，在解压后的项目根目录运行 `sh standalone/setup.sh`。首次构建需联网。向导使用终端显示的一次性安装码，默认端口 18280，仅绑定本机。远程手机需可信 HTTPS 和支持 WebSocket 的反向代理。
- **连接自己的服务器**，Android 可扫码、从相册读取站点码或手动填写地址。不同站点的登录和数据相互隔离。仅使用自建站时，App 不主动向官网查询更新。

## 使用前请留意

部分字体、动画、公式和媒体的表现取决于转换环境，正式演讲前请预览。Windows 模板需要先放入服务端并开启开关，再从个人文件库导出包含文稿的离线包。现场手机和电脑须能通过局域网互通。升级或迁移前请先备份站点。

原始作者 **benchuat** · [幕间官网](https://ppt.benchuat.cn:9696/) · [完整许可](https://github.com/BenChuat/mujian/blob/v1.0.0-beta.1/LICENSE) · [第三方声明](https://github.com/BenChuat/mujian/blob/v1.0.0-beta.1/THIRD_PARTY_NOTICES.md)

非商业使用免费，商业使用须另获书面授权。对外发布修改版或向他人提供修改后的在线服务须公开对应的完整源码、保留来源并说明改动。
