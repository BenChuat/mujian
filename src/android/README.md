# 幕间 Android 2.2.0

原生 Java 客户端。最低 Android 8.0（API 26），目标 API 36，正式包名 `cn.benchuat.mujian`，版本号 20200。由 **benchuat** 发起，来源为 [幕间官网](https://ppt.benchuat.cn:9696/)。使用条款见 [LICENSE](../../LICENSE) 和 [NOTICE](../NOTICE)。

<p align="center"><img src="../../docs/images/android-servers.png" width="300" alt="Android 2.1 首次启动选择服务器"></p>

[从幕间官网下载最新版 Android APK](https://ppt.benchuat.cn:9696/app)。此文档描述本版源码。官网与 App 内「我的 → 检查更新」共用同一份版本清单。

## 双文件与节奏练习

- 选稿可同时选择一份 PPTX 和一份 PDF，也可以先选其一再添加另一份。请从同一版 PPTX 按顺序导出完整 PDF，每页一张幻灯片。导出时可跳过所有隐藏页。两份合计上限 250 MB，画面为静态，不播放动画、音视频。
- 在文稿详情或讲稿区设置总时长，均分、按历史计时分配或逐页调整。个人库的计划按版本保存，公共作品、示例和临时稿的计划只在本次使用。提示不会发送给接收屏。
- 计时后点「重新练习」可以对比上一轮。保存个人稿的记录后可在回看中选择基准。对比只统计两次都计时的页，回看点任意行即可查看讲稿。
- 旧站点未部署配套接口时仍能使用单文件。双文件需要同时更新服务端，节奏计划在同步不可用时可临时使用。

## 连接你的站点

首次启动选择官方站，或进入自建服务器区域。也可先用内置三页示例离线练习。原先使用官方版的用户更新后会保留原站会话。

1. 在电脑上打开本站的 `/app/connect`，App 内选择「扫码连接」。可以用相机，也可通过系统文件选择器读取一张二维码图片，或手动填入 HTTPS 地址。
2. 框内显示目标地址后，核对域名和端口，再点击「检查地址」。App 只读取该地址的 `GET /api/instance`，不会随探测发送登录资料或跟随跳转。
3. 核对名称和域名，确认连接。登录所选站点账号。切换站点请打开「我的 → 服务器」。进行中的放映和文件传输需先结束。移除非当前站点会删除其本机登录凭据和偏好，不会删除远端账号。
4. 打开放映时，电脑可以直接使用手机分享的临时放映链接，也可进入所选站点的 `/tv` 输入 8 位码。练习只使用一台设备。接收页、验证邮件、WebSocket、上传、讲稿和下载均随站点切换。

| 连接方式 | 会发生什么 |
| --- | --- |
| 站点连接码 | 只识别 HTTPS 地址，检查后才选择实例 |
| 电脑放映页的临时配对码 | 为特定放映授权浏览器遥控 |
| 手机生成的本场放映链接或短码 | 在其他设备接收这次放映，不必登录手机账号 |

站点应部署在域名根路径，证书须由手机系统信任。连接码格式为 `https://slides.example.org/app/connect`。站点信息包含 `product=mujian`、`protocol=1`、`origin`、`name`、`version` 和 `capabilities`。根地址必须与站点返回的规范地址一致，站点别名和跨站重定向不会自动获信任。使用普通域名、Punycode 或完整的 IPv4 地址，暂不支持 IPv6 字面量、子路径部署或公网 HTTP。

### 隐私与更新

- 相机权限仅在点扫码时请求。拒绝后仍可选图或手动填写。帧与相册图片只在本机解码。选择文稿使用系统文件授权，用户主动选择上传方式后才发送文件。
- 不同协议、主机和端口分别存储账号凭据和偏好。内存中的文稿图片、用户状态和连接对象在切换时释放。没有跨站单点登录。
- 自建站模式不会自动向官方站查询更新。点击「检查更新」并确认后才查询官方分发端。下载和系统安装均需用户操作，安装时检查包名、版本、摘要与当前签名。自建站不能向官方客户端推送其他签名的更新。
- 「我的 → 关于与许可」在离线状态也可查看署名、第三方声明与软件许可。App 没有 WebView 界面或浏览器跳转。早期客户端升级时仅在官方站尝试迁移旧 Cookie。

## 从源码构建

需要 Linux、JDK 17、Android SDK Platform 36、Build Tools 36.0.0、平台工具、Python 3、curl、zip 和 sha256sum。以下命令在含 `compose.yaml` 的目录运行。使用 Git 克隆时先执行 `cd src`。将 SDK 路径替换为实际安装位置。签名目录与下载缓存应在仓库外单独保管。

```sh
umask 077
export ANDROID_HOME="$HOME/Android/Sdk"
export LIB_DIR="$HOME/.cache/mujian/android-libs"
export SIGNING_DIR="$HOME/.local/share/mujian-test-key"
export OUT="$PWD/android/out"
sh android/fetch-libs.sh "$LIB_DIR"
sh android/test-address.sh
```

首次本地构建时生成**自己的测试证书**。下列命令遇到已有目录会退出，避免覆盖已有口令。请在本地终端执行。不要在已有官方密钥目录里操作。

```sh
(
  set -eu
  umask 077
  mkdir -p "$(dirname "$SIGNING_DIR")"
  mkdir "$SIGNING_DIR"
  openssl rand -hex 32 > "$SIGNING_DIR/signing.pass"
  keytool -genkeypair -keystore "$SIGNING_DIR/signing.p12" \
    -storepass:file "$SIGNING_DIR/signing.pass" -alias mujian \
    -dname "CN=Local Test" -keyalg RSA -keysize 2048 -validity 3650
)
sh android/build.sh test
```

测试包 `cn.benchuat.mujian.qa` 与正式包可同时安装，仅测试构建允许连接本机 HTTP 回环地址。用 ADB 连接到专用测试机，将测试实例的公开地址设为 `http://127.0.0.1:8082`，并让主机 8082 端口可以访问该实例。

```sh
adb reverse tcp:8082 tcp:8082
adb install -r "$OUT/Mujian-local-test.apk"
# 进入任一主标签后执行
python3 android/verify_device.py --test
```

构建脚本在离线环境复核 Maven 依赖的 SHA-256，检查 DEX、许可、内置示例、域名规则、签名与对齐。测试包只用于开发。独立对外发行的修改版需要自己的包名、品牌、更新通道和签名，并满足源码、改动及署名要求。不要将签名材料、QA 安装包或私人服务器地址提交到仓库。

## 官方候选版与本地分发目录

`sh android/build.sh release` 使用指定签名目录构建正式候选文件。仅持有官方签名材料的维护者可以使用 `android/publish.py` 校验官方包并在**本地空目录**生成 `mujian-android.json`、小写文件名的 APK 与校验值。脚本不联网，不操作 GitHub。仓库只包含可公开核对的证书 SHA-256 指纹，不含任何密钥或口令。

```sh
mkdir -p "$OUT/distribution"
python3 -B android/publish.py "$OUT/Mujian-2.2.0.apk" "$OUT/distribution"
```

更新页面的本地部署方法见 [下载目录说明](../packages/README.md)。正式签名前请核对版本号和更新说明，保留已发布版本的对应源码。
