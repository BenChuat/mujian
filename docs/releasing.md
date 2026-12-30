# 在本地准备发行文件

本项目由 **benchuat** 维护，原始来源为[幕间官网](https://ppt.benchuat.cn:9696/)。下面所有打包步骤只生成本地文件，脚本不会创建远端仓库、推送代码、发布附件或自动部署。下载依赖与构建镜像可能需要联网。

## 版本与授权检查

1. 使用独立、无敏感历史的源码目录。不要从正在运行的站点目录打包。新项目首次公开前检查全部待提交文件及历史，包括截图、示例、地图、字体、第三方许可和锁文件下载地址。
2. 从 [LICENSE](../LICENSE)、[NOTICE](../NOTICE)、[第三方声明](../THIRD_PARTY_NOTICES.md) 和[贡献授权](../CONTRIBUTOR_AGREEMENT.md)核对贡献范围、归属及所需的上游源码。对外发布修改版时保留原始来源，写明维护者、改动、版本、非官方身份和对应源码地址。不要把官方签名或图标当作对第三方发布的授权。
3. 核对服务端 `siteinfo.py`、`compose.yaml`、`.env.example`、`CITATION.cff`、中英文首页和[发行说明](release-notes.md)的版本及下载链接。检查 Android 清单、更新说明、构建脚本及版本码。SDK 的接口协议单独编号。不要覆写已经对外发布的版本。
4. 明确检查变更路径。完整公开清单是 `tools/source-files.txt`，按区分大小写的 Unicode 顺序排列，每行一个相对于根目录的路径。部署文件见 `standalone/bundle.py` 和 `standalone/files.txt`，SDK 见 `bridge/distribution.py`。不要用工作区递归打包或不经复核地重建清单。

## 从干净源码生成基础附件

在仓库根目录运行，使用 Python 3.13。Git 工作区需要有本地提交，暂存区和工作区的受跟踪内容须与所选提交一致。从已校验的完整源码 ZIP 构建时没有 Git 历史，仍会检查路径清单及常见敏感内容。未列入清单的本地文件不会加入附件。

```sh
python3 -B -m tools.release --check
python3 -B -m tools.release --out dist/base
(cd dist/base && sha256sum -c SHA256SUMS)
```

基础集包括源码、自托管 ZIP、SDK、发行说明与校验清单。仅需部署包和 SDK 时可另行运行 `python3 -B -m standalone.bundle dist/service`。自托管包不含移动端构建环境或测试套件。需开发或重建全部组件时使用完整源码。校验值用于检查传输是否完整，不能替代可信发布者与签名验证。

## 可选的官方安装包

- [Android 构建](../android/README.md)需使用独立签名目录。测试包不能作为官方附件。维护者通过 `android/publish.py` 先验证正式包签名、版本、原生界面和资源，再生成独立的本地分发目录。下例假设该目录为 `android/out/distribution`。
- [Windows 构建](../windows/README.md)使用 `sh windows/build.sh`，默认生成 `packages/windows-x64.zip`。仅使用从该提交构建的空模板。**用户从个人库生成的 ZIP 包含文稿及讲稿，严禁公开。**
- 签名环境须与不受信任的构建或外部贡献隔离。禁止向代码仓库或附件复制私钥、签名口令和服务器凭据。修改许可、署名、依赖或源代码后，重新生成对应附件并复核。

```sh
python3 -B -m tools.release --out dist/complete \
  --android android/out/distribution \
  --windows packages/windows-x64.zip
(cd dist/complete && sha256sum -c SHA256SUMS)
```

可独立省略任一组件参数。使用不存在或空的输出目录。该步骤会检查源文件、二进制的必要结构和随附声明。Android 分发 ZIP 包含自建站所需的 APK 及版本清单。单独的 APK 供手机直接安装。详见[自建站下载目录](../packages/README.md)。

## 发布前验收

- 执行[开发测试](../CONTRIBUTING.md)。从生成的源码 ZIP 解压到空目录，重建基础附件，与同工具链生成的同版内容比对。核查 SDK 和安装包清单。确认没有真实密钥、账号、历史记录、网络地址或其他个人数据混入。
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
| `static/vendor/ppt-viewer.js` | 从 `renderer/engine-frame.js` 和 `renderer/package-lock.json` 按[开发指南](../CONTRIBUTING.md)构建 |

本版可在仓库根目录执行以下完整性检查。升级组件时同步更新许可信息、锁定版本和下列基准。

```sh
sha256sum -c - <<'CHECKSUMS'
baa8dfe7e1d9336b98e8986ba7e20ea15e7cdbea1ef42a59d59478632fa45a1d  static/vendor/echarts.min.js
ba588dfaf738bf8980e5da3b680ab1ce3f205af7577454c16f9c0506fe744df4  static/vendor/qrcode.js
52a022471cf3d9767b6fc32fac9aec9107711429cbc62c67d8d71f973da44433  static/vendor/ppt-viewer.js
CHECKSUMS
```

## 项目展示

维护中英文首页时同步核对移动端封面、减少动态效果时显示的静态截图、版本标签和下载入口。示例使用内置的《森林的语言》，不得出现真实的配对信息和用户资料。仓库的外部分享图可使用[幕间分享封面](showcase/social-preview.png)，大小为 1280 × 640 像素。
