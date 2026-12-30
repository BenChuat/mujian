# 第三方软件与来源

幕间 Mujian 由 benchuat 发起。项目来源为 [幕间官网](https://ppt.benchuat.cn:9696/)。本项目的非商业条款仅覆盖项目有权许可的部分，以下内容保留上游协议及版权。使用下游软件包时，请一并保留实际包含的许可证、NOTICE 与版权声明。

## 随源码提供的网页资源

| 组件 | 版本与出处 | 许可及随附文件 |
| --- | --- | --- |
| @web-ppt/core 和 @web-ppt/viewer-core | [0.8.0](https://www.npmjs.com/package/@web-ppt/core/v/0.8.0)，unStone | MIT，`static/vendor/ppt-viewer-LICENSE.txt` |
| [fflate](https://github.com/101arrowz/fflate) | 0.8.2，Arjun Barrett | MIT，同上。依赖与打包入口见 `renderer/package.json` |
| [node-qrcode](https://github.com/soldair/node-qrcode) | Ryan Day 等，浏览器构建 | MIT，`static/vendor/qrcode.LICENSE` |
| [Apache ECharts](https://github.com/apache/echarts/tree/6.0.0) | 6.0.0 | Apache-2.0 及组件许可，`static/vendor/echarts-licenses/` |
| [GeoJSON 地图](https://github.com/apache/echarts/tree/4.9.0/map/json) | Apache ECharts 4.9.0 | `static/maps/LICENSE`、`NOTICE`、`SOURCES.txt`。地图仅为活动概览示意 |

管理地图的交互思路参考了 Paper Radar。本版独立实现了地图注册、统计和区域切换。地图数据及图表库出处详见 `static/maps/SOURCES.txt`。没有随附 IP 地址数据库、Paper 服务、Paper 数据或站点凭据。若另行配置地理数据，应遵守对应数据提供者的许可与隐私要求。

## Android

APK 使用下列 Apache License 2.0 库。源码树附带 `third_party/Apache-2.0.txt`，应用内「我的 → 关于与许可」可查看文本。精确坐标和 SHA-256 见 `android/fetch-libs.sh`。

- [OkHttp 4.12.0](https://github.com/square/okhttp) 和 [Okio JVM 3.6.0](https://github.com/square/okio)，Square, Inc. 及贡献者。
- [Kotlin 标准库 1.9.25](https://github.com/JetBrains/kotlin) 和 [Annotations 13.0](https://github.com/JetBrains/java-annotations)，JetBrains s.r.o. 及贡献者。
- [ZXing Core 3.5.3](https://github.com/zxing/zxing/tree/zxing-3.5.3)，ZXing authors。仅在设备上识别站点二维码。

OkHttp 内含的 [Public Suffix List](https://publicsuffix.org/) 数据另按 [Mozilla Public License 2.0](https://mozilla.org/MPL/2.0/) 提供。APK 保留其原始 NOTICE 与压缩数据，并在 `assets/third-party/public_suffix_list.dat` 中附可编辑的同版规则。项目不对这些数据施加额外的非商业限制。

## 安装或构建时获取的组件

- Web 依赖由根目录 `requirements.txt` 指定，包括 FastAPI、Starlette、Uvicorn、websockets、python-multipart、Jinja2、tzdata 及其依赖。运行环境使用 Python 与 SQLite。保留各软件包内的许可证。
- 转换服务使用 [LibreOffice](https://www.libreoffice.org/about-us/licenses/) 的独立命令行进程、Noto 和 Liberation 字体族、[pypdfium2 与 PDFium](https://github.com/pypdfium2-team/pypdfium2#licensing)（含 PDFium 内嵌依赖）、[ReportLab](https://pypi.org/project/reportlab/)、lxml 和 Pillow。版本及安装方式见 `standalone/Converter.Dockerfile`。保留 wheel 中完整许可文件。字体、操作系统组件及 LibreOffice 采用各自许可。
- Windows 离线运行时采用 Python 官方嵌入版及 PyPI wheel。来源和完整性校验见 `windows/runtime.lock.json`。离线包内保留 Python 和第三方依赖的许可。[PyWinRT 3.2.1](https://github.com/pywinrt/pywinrt/blob/v3.2.1/LICENSE) 系列模块适用 MIT 许可，详见 `third_party/PyWinRT-LICENSE.txt` 及模板内 `runtime/PyWinRT-LICENSE.txt`。构建工具与 Android SDK 不随源码包分发。
- 本仓库提供镜像构建配方。若另外分发容器镜像、SDK 嵌入的第三方产物或修改过的二进制，应按实际版本逐项保留第三方声明，履行适用的源码提供等要求。幕间的商业授权不替代这些许可。
