# 幕间 Mujian · 独立部署

[幕间官网](https://ppt.benchuat.cn:9696/) · 原始作者 **benchuat** · 服务端 1.0.0-beta.2

在一台机器上提供文件库、转换、放映、手机控制、演讲练习、公共作品、账号管理和 SDK 接入。各站点的管理员、账号、文件、容量、审计与备份相互独立。没有统一登录、云端同步或向官网注册实例的步骤。安卓用户可主动切换站点。

以下命令均从含 `compose.yaml` 的项目根目录运行。使用 Git 克隆时先执行 `cd src`。下载自托管 ZIP 时直接进入解压后含 `compose.yaml` 的目录。

## 本机体验

需要支持 Linux 容器的 Docker Engine 25 或更高版本及 Compose v2.24 或以上。建议 x86-64、至少 2 个可用核心、4 GB 可用内存，另为镜像、临时转换、文稿和备份留出磁盘。ARM 未经验证。默认从上游下载镜像、系统软件包与 Python 依赖，首次构建需联网。

```sh
sh standalone/setup.sh
```

脚本只在缺少 `.env` 时从示例生成文件，依次构建 Web 与转换镜像，启动三个容器，等待 Web 就绪，然后在终端显示一次性安装码。打开 [本机安装页](http://127.0.0.1:18280/setup)，按向导完成设置。首次初始化也可直接运行 `docker compose up -d --build`，然后单独查看安装码。

```sh
docker compose exec -T web python -m standalone.launch code
```

1. 填写站名和浏览器实际访问的完整地址。填写一次性安装码，设置 `admin` 的邮箱与密码。**没有预置的通用密码**。使用密码管理器保存管理员凭据。
2. 设置站点总容量、个人默认容量、公共作品、邮件及注册。首次可关掉注册和邮件，由管理员创建用户。开启自助注册须配置可用的邮件服务。SMTP 使用 STARTTLS 或 SSL。请使用邮件服务商的应用授权码。
3. 核对后提交。Web 会切换为正式服务，安装码失效。打开登录页，用 `admin` 登录。若数据卷已经有管理员，只会设置站点参数，不会改写原有管理员密码。

进入「管理 → 用户」创建账号，用合成文稿做一次上传和放映。首页「使用指南 → 一个人练习」可打开三页示例。还可以在终端运行以下检查，无须上传用户文稿。

```sh
docker compose ps
sh standalone/check.sh
```

自检读取本站服务、管理员可用性、数据与转换目录、基础转换依赖及可选下载件。它不打印密码、验证码、Cookie 或用户资料，也不对外发起网络探测。HTTPS 可达性、SMTP 实际投递和文稿渲染质量仍需用真实设备或测试账号验收。

## NAS 和手机连接

建议先配置 HTTPS，再完成安装。准备一条在放映电脑和手机上都能解析的专用域名，例如 `slides.example.org`，安装两台设备均信任的证书。可以使用内网域名解析或 VPN。手机需要访问本站的实际网络路径。

```text
手机或放映设备
   └─ HTTPS / WSS → 反向代理 443 或指定外部端口
                      └─ HTTP / WebSocket → 127.0.0.1:18280 → web:8000
                                                                 │
                                                             data 卷
                                                                 │
                                                               queue
                                                                 │
                                                             work 卷
                                                                 │
                                                             converter
```

- Web 是唯一需要对代理提供入口的容器。队列与转换容器无网络。Web 使用 SQLite、一个进程和内存中的实时状态，不要直接把 Web 副本数增加到多个。
- 默认映射 `127.0.0.1:18280`，适合同机代理。在 QNAP 或群晖反向代理中，目标设为 HTTP、主机 127.0.0.1、端口 18280。启用 WebSocket，保留原始 Host 及外部端口，覆盖转发地址头，允许至少 260 MB 的请求体，关闭代理请求与响应缓冲，延长连接超时。示例见 `standalone/nginx.conf.example`。
- 独立的代理容器不能通过它自己的 127.0.0.1 访问宿主机。可以让代理加入专用 Docker 网络，以上游 `web:8000` 转发。也可以仅绑定 NAS 的特定内网地址，再用防火墙限制仅代理可达。**不要直接把数据卷、Docker 接口或 NAS 管理端口转发到公网。**
- 若需记录真实客户端地址，先确认容器实际收到的反代源地址，再给 `TRUSTED_PROXY_CIDRS` 配置可信单机地址或专用子网。代理必须覆盖外部伪造的转发头。不要信任全部网络。
- 公开地址必须匹配访问来源，包含非标准端口，不能带路径前缀。仅本机允许 HTTP 回环地址。Docker Engine 28 之前的本机端口映射在部分二层网络仍可能被访问，须同时设置网络边界。参见 [Docker 端口发布说明](https://docs.docker.com/engine/network/port-publishing/) 与[启动健康检查要求](https://docs.docker.com/reference/dockerfile/#healthcheck)。

### 已经安装在本机，如何改成远程访问

先部署好证书与反代，在部署目录执行以下命令，将示例域名替换成实际入口。

```sh
docker compose exec -T web python -m standalone.manage --url https://slides.example.org
docker compose restart web queue
sh standalone/check.sh
```

在手机和电脑上分别访问 `/about`。安卓 2.1.0 起，在 App 中用「我的 → 服务器 → 扫码连接」扫描网页上的手机连接码，核对域名和站名后再登录。站点码只含公开网址，不会登录、授权或配对放映。电脑端点击放映后显示的是另一种临时配对码，用于本次遥控。没有安装 App 的用户可直接使用手机浏览器打开 `/mobile`，接收设备打开 `/tv`。

## 常用设置

```sh
# 查看非敏感配置摘要
docker compose exec -T web python -m standalone.manage

# 改站名、开启公共作品、调整默认个人与站点容量
docker compose exec -T web python -m standalone.manage --name "读书会" --gallery on --user-gb 2 --site-gb 100
docker compose restart web queue
```

修改默认容量不追溯改写已有用户。已注册用户按「管理 → 用户」中的个人额度处理。关闭公共作品会隐藏页面和阻止新访问，保留已有发布数据。重新开启之前应检查已有公开内容。

启用邮箱时，先等当前放映结束，再暂停 Web 和队列，使用临时管理容器交互输入邮件密码。命令行中不写密码。更换 SMTP 主机、用户、端口或传输模式需要重新输入。建议用测试账号先验证收信，再开放注册。

```sh
docker compose stop web queue
docker compose run --rm --no-deps web python -m standalone.manage --mail on --smtp-host smtp.example.org --smtp-port 587 --smtp-security starttls --smtp-from team@example.org --smtp-user team@example.org --smtp-password
docker compose up -d --no-build --pull never
docker compose exec -T web python -m standalone.manage --signup on
docker compose restart web queue
```

关闭邮件使用 `--mail off`，注册同步关闭。站点配置和 SMTP 凭据存放在数据卷的私有配置目录内，限制对卷和 Docker 主机的管理权限。网站密码修改需要邮件验证。未启用邮件的站点请妥善保管管理员凭据。

`.env` 只配置部署参数。更改后用 `docker compose up -d --no-build --pull never` 重建需要更新的容器。示例见 `.env.example`。

| 参数 | 默认值或含义 |
| --- | --- |
| LISTEN_ADDR / HTTP_PORT | 127.0.0.1 / 18280 |
| COMPOSE_PROJECT_NAME | mujian。多套安装各自使用独立项目名和端口，项目名决定卷名 |
| MUJIAN_IMAGE_PREFIX / MUJIAN_TAG | 本地镜像命名前缀和版本，默认 local/ 和 1.0.0-beta.2 |
| MUJIAN_REPOSITORY | 暂留空。可选公开 GitHub 仓库的 HTTPS 地址 |
| MUJIAN_SOURCE_URL | 运行版本完整源码的公开 HTTPS 地址，优先于仓库首页 |
| MUJIAN_CHANGES | 修改者、版本和改动摘要，显示在关于页 |
| PPT_WINDOWS_PACKAGES | 0，安装匹配的 Windows 模板后再启用 |

自托管包不含 APK 和 Windows 二进制。手机从[幕间官网下载最新版 APK](https://ppt.benchuat.cn:9696/app)后即可连接自建站。站点需要提供 Windows 离线导出或内网分发时，按 `packages/README.md` 配置。外部网站接入示例见 `sdk/README.md`。可选离线 IP 地区库见 `geoip/README.md`。

## 备份与迁移

备份含私人文稿、讲稿、个人资料、密码校验值、操作记录和应用授权配置。**仅将备份写入受保护的仓库外目录，离线加密保管。** 等待上传和转换完成后再操作。为防止命令中途失败，文件写完后再改名。

```sh
umask 077
mkdir -p "$HOME/mujian-backups"
dst="$HOME/mujian-backups/backup-$(date +%Y%m%d-%H%M%S).tar.gz"
docker compose exec -T web python -m standalone.snapshot export > "$dst.partial" && mv "$dst.partial" "$dst"
```

备份保留文稿、放映记录、账号及接入应用绑定。不会恢复登录会话、邮件验证码、临时连接、屏幕信任、临时文稿或转换缓存。站点地址、SMTP 密码、部署参数和证书需单独管理。对外部集成密钥，如源系统已不再可信，应在迁移后由管理员轮换或撤销。

在**尚未启动过的全新项目和空数据卷**中恢复。先准备同一版本的镜像和独立 `.env`。如同机演练，记得换项目名和端口。不要对运行中的实例执行恢复。

```sh
docker compose run --rm --no-deps -T web python -m standalone.snapshot restore < "$dst"
sh standalone/setup.sh offline
```

恢复会拒绝非空数据卷。完成向导、使用原管理员账号登录，重新核对文稿、站点地址、邮件和设备。确认无误后再切换流量。

## 升级、回退和离线部署

### 从 Beta 1 升级

1. 等放映、上传和转换结束，在旧目录按上文「备份与迁移」导出备份。保留旧版源码、镜像、站点设置、密钥和 `.env`。运行 `docker compose ps -q web`，记下正在运行的 Web 容器 ID。
2. 将 Beta 2 自托管 ZIP 解压到新目录，把原来的 `.env`、自定义部署配置、可选的 `packages/` 下载件和 `geoip/` 地区库迁过去。使用完整源码时，新部署目录为 `src/`。保持原来的 Compose 项目名、端口和数据卷。若旧配置显式指定了 `MUJIAN_TAG`，更新为 `1.0.0-beta.2`，也可以删除该项使用新版默认值。若填写了 `MUJIAN_SOURCE_URL`，请指向本次部署的实际源码。
3. 在新目录执行 `docker compose ps -q web`，确认结果与上一步记录的 ID 相同。如果为空或不同，先核对项目名和部署配置。执行 `docker compose config --images` 核对新版镜像，再运行 `sh standalone/setup.sh`。等待三个服务启动后执行 `sh standalone/check.sh`。首次启动会创建保存双文件信息和节奏计划的新表，无需重新导入已有文稿。
4. 用原账号登录，打开旧文稿和历史记录。若意外出现首次安装向导，先停止操作并核对项目名及数据卷。用幕间 Android 2.2.0 或更新版连接本站，即可使用双文件上传与节奏计划同步。

### 回退和离线部署

- 如需回退，请先保留升级后的数据，再用旧版和新建的空数据卷恢复升级前的备份。Beta 1 无法处理双文件转换任务。升级后产生的文稿和记录不在升级前的备份中。
- 可在同架构、可联网的可信构建机执行 `docker compose build web converter`，使用 `docker compose config --images` 核对标签，执行 `docker save -o mujian-images.tar $(docker compose config --images | sort -u)`。在离线机执行 `docker load -i mujian-images.tar`，用同版源码和镜像前缀运行 `sh standalone/setup.sh offline`。该选项只使用本地镜像。公开再分发镜像前须单独核对系统及第三方组件的许可。
- 暂停服务使用 `docker compose stop`。**不要使用带卷删除参数的清理命令**，避免丢失文稿。更换项目名后看似空站，先核对卷名再决定是否初始化。

## 故障定位

| 现象 | 先检查 |
| --- | --- |
| 网页显示首次安装 | 项目名、数据卷是否正确。安装码在部署终端获取 |
| 上传时返回 413 或连接中断 | 检查反代上传上限、缓冲和超时。双文件按 PPTX 和 PDF 合计计算 250 MB 上限 |
| 转换一直等待 | `docker compose ps`、`sh standalone/check.sh`、工作卷空间和转换日志 |
| 手机连接失败或返回 403 | 证书、DNS、外部端口、公开网址、原始 Host 和 WebSocket 升级头 |
| 自建站未收到邮件 | 服务器到 SMTP 的网络、发件地址、授权码和加密模式。自检不会发测试邮件 |
| 公式或字体不符 | 从同版 PPTX 导出 PDF，上传时选「双文件」。PDF 提供静态画面，PPTX 提供逐页讲稿 |
| 双文件页数不符 | 每页只导出一张幻灯片，按原顺序保留全部隐藏页或跳过全部隐藏页。页数相符时仍需预览核对顺序 |

仅在本机查看 `docker compose logs --tail 60 web queue converter`。对外报告前移除身份和文稿信息。

非商业使用免费。对外发布修改版或以修改版提供网络服务，需公开对应源码和署名。商业使用需另获书面许可。完整条款见根目录 LICENSE、NOTICE 和 THIRD_PARTY_NOTICES.md。
