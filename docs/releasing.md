# 在本地准备发行文件

本项目由 **benchuat** 维护，原始来源为[幕间官网](https://ppt.benchuat.cn:9696/)。下面所有打包步骤只生成本地文件，脚本不会创建远端仓库、推送代码、发布附件或自动部署。下载依赖与构建镜像可能需要联网。

使用完整仓库，先在仓库根目录执行 `cd src`。下文的构建命令和应用文件路径以 `src/` 为起点。自托管 ZIP 只保留服务运行所需文件，不能用于重建完整源码包。

## 版本与授权检查

1. 使用独立、无敏感历史的源码目录。不要从正在运行的站点目录打包。新项目首次公开前检查全部待提交文件及历史，包括截图、示例、地图、字体、第三方许可和锁文件下载地址。
2. 从 [LICENSE](../LICENSE)、[NOTICE](../src/NOTICE)、[第三方声明](../src/THIRD_PARTY_NOTICES.md) 和[贡献授权](CONTRIBUTOR_AGREEMENT.md)核对贡献范围、归属及所需的上游源码。对外发布修改版时保留原始来源，写明维护者、改动、版本、非官方身份和对应源码地址。不要把官方签名或图标当作对第三方发布的授权。
3. 核对服务端 `siteinfo.py`、`compose.yaml`、`.env.example`、`../CITATION.cff`、中英文首页和[发行说明](release-notes.md)的版本及下载链接。检查 Android 清单、更新说明、构建脚本及版本码。SDK 的接口协议单独编号。不要覆写已经对外发布的版本。
4. 明确检查变更路径。完整公开清单是 `tools/source-files.txt`，按区分大小写的 Unicode 顺序排列，每行一个相对于仓库根目录的路径。部署文件见 `standalone/bundle.py` 和 `standalone/files.txt`，SDK 见 `bridge/distribution.py`。不要用工作区递归打包或不经复核地重建清单。

## 从干净源码生成基础附件

在 `src/` 内运行，使用 Python 3.13。Git 工作区需要有本地提交，暂存区和工作区的受跟踪内容须与所选提交一致。从已校验的完整源码 ZIP 构建时没有 Git 历史，仍会检查路径清单及常见敏感内容。未列入清单的本地文件不会加入附件。

```sh
python3 -B -m tools.release --check
python3 -B -m tools.release --out dist/base
(cd dist/base && sha256sum -c SHA256SUMS)
```

基础集包括源码、自托管 ZIP、SDK、发行说明与校验清单。仅需部署包和 SDK 时可另行运行 `python3 -B -m standalone.bundle dist/service`。自托管包不含移动端构建环境或测试套件。需开发或重建全部组件时使用完整源码。校验值用于检查传输是否完整，不能替代可信发布者与签名验证。

## 官网 Android 更新

[Android 构建](../src/android/README.md)使用独立签名目录。官方 Android 只在[幕间下载页](https://ppt.benchuat.cn:9696/app)和应用内更新。GitHub 保留对应源码，发行附件不再包含 APK 或 Android 分发 ZIP。中英文首页、发行说明里的手机安装链接始终指向官网下载页。

1. 核对新版的包名、正式证书、递增版本码、最低支持系统和更新说明。测试从上一版覆盖安装以及全新安装。
2. 在隔离的发布环境用 `android/publish.py` 核验签名和资源。保留上一版安装包和清单。发布时先写入带版本号的 APK，再原子切换同目录的 `mujian-android.json`。
3. 未登录访问 `/app` 与 `/api/android/update`，确认版本一致。分别下载网页安装包和带版本码的更新包，核对 SHA-256、大小及正式签名。记录与安装包对应的公开源码地址和构建提交。

## 可选的 Windows 离线模板

[Windows 构建](../src/windows/README.md)使用 `sh windows/build.sh`，默认生成 `packages/windows-x64.zip`。仅使用从该提交构建的空模板。**用户从个人库生成的 ZIP 包含文稿及讲稿，严禁公开。**

```sh
python3 -B -m tools.release --out dist/complete --windows packages/windows-x64.zip
(cd dist/complete && sha256sum -c SHA256SUMS)
```

选择不存在或为空的输出目录。脚本检查模板内容和随附声明。详见[自建站下载目录](../src/packages/README.md)。

## 发布前验收

- 执行[开发测试](../.github/CONTRIBUTING.md)。从生成的源码 ZIP 解压到空目录，重建基础附件，与同工具链生成的同版内容比对。核查 SDK 和安装包清单。确认没有真实密钥、账号、历史记录、网络地址或其他个人数据混入。
- 用**新建**的独立 Compose 项目、独立镜像前缀及测试端口，从自托管 ZIP 安装。执行 `sh standalone/check.sh`。检查首次设置、再次启动、登录、上传、隐藏页、配对及撤销、放映与不保存、练习与备份恢复。校验没有配置邮件和地区库时的行为。
- 将移动端和 Windows 附件放入测试站点，核对下载内容、安装及更新，使用两台设备测试。对照两个独立站点确认不会串用账号和文稿。记录尚未实测的系统、硬件和网络条件。
- 发布时应提供准确对应的完整源码。保留公开、免登录且可长期访问的版本地址。自建站可配置 `MUJIAN_REPOSITORY`、`MUJIAN_SOURCE_URL` 和 `MUJIAN_CHANGES`。原版可参考 `.env.example`，将仓库设为 `https://github.com/BenChuat/mujian`，源码地址指向所部署的具体标签或提交。对外提供修改版前须将对应源码实际公开并在关于页验证链接。
- 在确定要对外发布时，单独复核目标仓库、可见性、提交和附件。无需把签名产物、安装包、运行数据或私有验收日志放进 Git 历史。

## 核对网页构建产物

本版使用下面的原始路径。可在独立构建目录从 npm 下载指定版本并校验完整性，再用 `cmp` 或 `sha256sum` 与本地文件核对。不要从 CDN 在用户浏览时动态加载这些依赖。

| 仓库内容 | 对应来源 |
| --- | --- |
| `static/vendor/qrcode.js` | `qrcode@1.5.1` 的 `build/qrcode.js` |
| `static/vendor/echarts.min.js` | `echarts@6.0.0` 的 `dist/echarts.min.js` |
| `static/maps/` 下 36 个 JSON 文件 | `echarts@4.9.0` 的 `map/json/`，保留目录结构与原许可 |
| `static/vendor/ppt-viewer.js` | 从 `renderer/engine-frame.js` 和 `renderer/package-lock.json` 按[开发指南](../.github/CONTRIBUTING.md)构建 |

本版可在 `src/` 执行以下完整性检查。升级组件时同步更新许可信息、锁定版本和下列基准。

```sh
sha256sum -c - <<'CHECKSUMS'
baa8dfe7e1d9336b98e8986ba7e20ea15e7cdbea1ef42a59d59478632fa45a1d  static/vendor/echarts.min.js
ba588dfaf738bf8980e5da3b680ab1ce3f205af7577454c16f9c0506fe744df4  static/vendor/qrcode.js
52a022471cf3d9767b6fc32fac9aec9107711429cbc62c67d8d71f973da44433  static/vendor/ppt-viewer.js
CHECKSUMS
```

## 项目展示

维护中英文首页时同步核对移动端封面、减少动态效果时显示的静态截图、版本标签和下载入口。示例使用内置的《森林的语言》，不得出现真实的配对信息和用户资料。仓库的外部分享图可使用[幕间分享封面](showcase/social-preview.png)，大小为 1280 × 640 像素。
