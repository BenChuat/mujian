# 在隔离环境复测首条翻页延迟

只在独立测试实例上运行。为每轮测试创建空数据目录和合成文稿。不要挂载生产数据库、使用个人账号或将测试日志放进源码包。

在同一台 Linux 主机运行一个测试服务和一个测试客户端。服务使用平台的 Python 依赖，客户端还需安装 `httpx` 和 `websockets>=15`。下面的命令从含 `compose.yaml` 的项目根目录运行，若从 Git 克隆请先执行 `cd src`，创建临时数据、两页测试文稿和只供本次测试使用的登录会话。

```sh
scratch=$(mktemp -d "${TMPDIR:-/tmp}/ppt-room-latency.XXXXXXXX")
mkdir -m 700 "$scratch/data"
export DATA_DIR="$scratch/data" PPT_TIMING_OUTPUT="$scratch" PPT_TIMING_FIXTURE=1
export ADMIN_EMAIL= SMTP_HOST=
export BASE_URL=http://127.0.0.1:18258
export PYTHONPATH="$PWD:$PWD/tests/diagnostics"
uvicorn room_latency_probe:instrumented --host 127.0.0.1 --port 18258 --workers 1 \
    --no-proxy-headers --ws-max-size 8388608 --no-access-log --log-level warning &
probe_pid=$!
until curl -fsS "$BASE_URL/healthz" >/dev/null 2>&1; do kill -0 "$probe_pid" || break; sleep 1; done

python tests/diagnostics/room_latency_client.py collect --directory "$PPT_TIMING_OUTPUT" \
    --url "$BASE_URL" --origin "$BASE_URL" --sequence 1
python tests/diagnostics/room_latency_client.py collect --directory "$PPT_TIMING_OUTPUT" \
    --url "$BASE_URL" --origin "$BASE_URL" --sequence 2 --overlap 5

kill -USR1 "$probe_pid"
until test -s "$PPT_TIMING_OUTPUT/stages.json"; do sleep 1; done
python tests/diagnostics/room_latency_client.py report --directory "$PPT_TIMING_OUTPUT"
kill "$probe_pid"
wait "$probe_pid"
unset DATA_DIR PPT_TIMING_OUTPUT PPT_TIMING_FIXTURE BASE_URL PYTHONPATH ADMIN_EMAIL SMTP_HOST
unset PPT_TIMING_OWNERS PPT_TIMING_LARGE PPT_TIMING_REUSE_STALL_MS
```

第一轮等十个房间全部成功配对后计时，每个房间真切换八次页面。第二轮仍等待原来的十个房间完成配对，然后在五个新建房间的请求进行期间发令，测量其他房间持久化操作对播放的影响。每轮指定一个新的 `--sequence`。报告分别给出各房间第一条、后续指令的中位数与 p95，单位为毫秒。

## 双文件、节奏与排练对比

- 用 `node tests/diagnostics/pace_math.mjs` 检查 1 至 600 页的分配、跳页、回看和计时阈值。Android 等价测试见 `android/test/README.md`。
- 在空白测试目录准备四个合成文件。生成时使用带 Pillow 和 python-pptx 的开发环境。运行时无需给服务器另装 python-pptx。
- 在隔离转换器里挂载这四个文件，设置 `PAIR_FIXTURE` 为目录路径，以项目根目录为 `PYTHONPATH` 执行 `python tests/diagnostics/paired_pages.py`。按像素检查完整 PDF 和跳过隐藏页的 PDF，并拒绝页数不符的文稿。
- 使用下方单机练习的测试实例，启动独立的转换进程 `python worker.py convert` 和队列进程 `python worker.py queue`。两者共享空白的 `WORK_DIR`，队列和测试网站共享测试用的 `DATA_DIR`。转换器禁止联网。设置 `PAIR_FIXTURE` 后执行 `python tests/diagnostics/pace_browser.py`，验证真实上传、跨次对比、讲稿跳转、演讲者视图及配对断线重连。
- 用上方的独立十用户延迟测试，加上 `--independent --config --bootstrap --timer --pace`，验证每场的目标只随该场遥控器授权配置下发。

```sh
export PAIR_FIXTURE="$(mktemp -d)"
PYTHONPATH=tests/diagnostics python -c 'import os, pathlib, paired_pages; paired_pages.fixture(pathlib.Path(os.environ["PAIR_FIXTURE"]))'
```

## 单机练习

使用两个终端，在同一台机器的项目根目录操作。服务端只使用新建的临时目录。不要指向正式数据。可选的 `PRACTICE_SLIDES` 目录可提供 1 到 7 编号的 PNG 及同名 WebP 缩略图，否则脚本会生成纯色测试页。

```sh
export BASE_URL=http://127.0.0.1:8082 PYTHONPATH="$PWD"
export DATA_DIR="$(mktemp -d)" ADMIN_EMAIL= SMTP_HOST= PRACTICE_FIXTURE=1
python tests/diagnostics/practice_fixture.py
uvicorn app:app --host 127.0.0.1 --port 8082 --no-access-log
```

第二个终端使用带 Playwright 的 Python 运行 `python tests/diagnostics/practice_browser.py`。可通过 `CHROMIUM_PATH` 指定浏览器，通过 `PRACTICE_SHOTS` 指定已创建的截图目录。脚本使用测试身份和独立游客环境，验证免登录示例、隐藏页、空备注、长稿滚动、脱稿、全屏、键盘、旋转、分隔条、双指缩放、后台暂停、返回和重练。测试还会模拟加载中取消、单页图片故障和首次保存回复丢失，确认重试后正确回看，核对练习不改变另一个已配对屏幕。结束后停止本次本地测试服务。

手机本地文件用例通过浏览器选稿，拦截上传请求并返回预先准备的临时稿 ID，随后通过实际进度接口、转换完成弹窗和练习界面验证。此用例不运行文档转换器。

## 手机选稿、返回和换稿

使用隔离实例 `http://127.0.0.1:8082`，准备两份已批准的公共作品。浏览器回归需要 Playwright，可通过 `CHROMIUM_PATH` 指定已安装的 Chromium。执行 `python tests/diagnostics/cast_switch_browser.py`，会在两个独立的游客环境里检查预览不建场、撤销未使用的邀请码、继续原场、取消或确认切换，以及清空旧屏幕。个人稿的保存和失败重试由 `tests/test_cast.py` 覆盖。

## Android 发起的十场同步放映

在独立测试库准备一份至少两页的已批准公共作品。将单 worker 的测试实例绑定到 `http://127.0.0.1:8082`，使用相同的 BASE_URL。测试客户端需要 Python 3.11 以上、httpx 和 websockets 15 以上。

```sh
python tests/diagnostics/cast_rooms.py
```

程序使用独立的游客身份和屏幕凭据，分别用短码与链接兑换。测量配对、图片下载、翻页到达和模拟回执。结果不包含终端解码、显示器绘制和公网传输。结束时每场都显式放弃保存。

## 十个独立用户同时配对

使用 Python 3.11 或更新版本。在上面的新目录示例中，启动服务前加上 `export PPT_TIMING_OWNERS=10 PPT_TIMING_LARGE=1`，把两次 `collect` 换成下面的命令，再按原步骤发信号、生成报告并停止服务。复现 NAS 配置时，服务端使用项目 Web 镜像和用户 10001 运行，先确认 `PYTHONMALLOC=mimalloc python -c 'import sqlite3; print(sqlite3.sqlite_version)'` 能运行且版本至少为 3.51.3。在新版的 `uvicorn` 命令前单独加上 `PYTHONMALLOC=mimalloc`。每轮的旧版与新版使用不同的空目录。旧版使用默认分配器，启动旧代码时引用同一份探针和客户端，并去掉 `--bootstrap`，这样会通过 HTTP 取得遥控配置。

```sh
collect_pairings() {
    python tests/diagnostics/room_latency_client.py collect --directory "$PPT_TIMING_OUTPUT" \
        --url "$BASE_URL" --origin "$BASE_URL" --steps 15 --idle 2.6 "$@"
}
collect_pairings --sequence 1 --rooms 1
for sequence in 2 3 4 5 6 7 8; do
    overlap=5
    if [ "$sequence" = 2 ]; then overlap=0; fi
    collect_pairings --sequence "$sequence" --rooms 10 --independent --config \
        --synchronized --bootstrap --timer --overlap "$overlap" || break
done
```

单场预热不进入十场统计。每份合成课件有 102 页，重用两张小图。客户端核对课件、所属房间、讲稿、错误配对码、计时、页码与确认。各阶段同步发起请求，统计单个设备的实际等待。首条翻页前等待 2.6 秒，后六批还提前 120 毫秒发起五次额外建房。主建房在 `create`，额外建房在 `overlap_create`。报告按参数分组，列出 P50、P95、P99、最大值和严格超过 500 毫秒的次数。出现 `failed-*.json` 时保留失败记录，查明原因后使用新目录重测。

模拟日志复用停顿时用独立的内存临时目录，在启动测试服务前另加 `export PPT_TIMING_REUSE_STALL_MS=650`，将序号扩展到 31。探针在完整回写后的下一次有变更的私有进度提交前等待。服务端输出 `Synthetic WAL reuse pause` 的次数才是实际触发数。该方法用于隔离特定停顿，无法模拟整机 I/O 饱和。线上入口不加载探针。

验证较长的配对停顿时，将上面的 `--idle 2.6` 改为 `--idle 9.5`，在有、无模拟停顿的独立数据目录分别测试。使用自签名证书时，服务和客户端 URL 都要改成 `https`，证书需包含回环测试地址。给 Uvicorn 增加 `--ssl-keyfile` 和 `--ssl-certfile`，给健康检查的 curl 增加 `--cacert`，给客户端增加 `--ca`，用测试证书作为信任锚。请保留正常证书校验。不要复制正式站点的私钥。

对照时按发令到投影收到对应页码统计 `all_turns`，`confirmed_turns` 还要求遥控端收到提交确认。配对阶段的 `display` 单独统计放映端配置与连接的建立过程。先看每批第一条的分布，再看后续切页，另列 `verify_to_ready` 和建房等阶段。多个房间可能在等待同一次磁盘写入，十次超限可能只涉及一批。日志里的 `since_checkpoint_ms` 仅记录距最近一次后台完整回写的时间，单凭这一项无法确定等待来自日志头同步。

浏览器验证另开一个全新的默认测试目录并启动上面的服务。准备好 Chromium，执行 `python tests/diagnostics/paired_bootstrap_browser.py --directory "$PPT_TIMING_OUTPUT" --url "$BASE_URL"`。它检查等待连接的授权与首帧配置、连接异常和首帧超时的自动回退，以及翻页、刷新重连和不保存结束。结束后停止本次测试服务并回收临时目录。

## 两条网络分别限速和抖动

从项目根目录运行，使用 Python 3.11+、`httpx>=0.28`、`websockets>=15` 和支持快速配对的 NAS Web 环境。`two_links.py` 只连接本机回环的临时 TLS 服务，每台设备分别模拟延迟、抖动和每条连接的上下行带宽。它不修改路由、宿主代理或网卡设置。

```sh
scratch=$(mktemp -d /tmp/ppt-net.XXXXXXXX)
export DATA_DIR="$scratch/data" PPT_TIMING_OUTPUT="$scratch" PPT_TIMING_FIXTURE=1
export PPT_TIMING_OWNERS=10 PPT_TIMING_LARGE=1
export BASE_URL=https://127.0.0.1:18258 PYTHONPATH="$PWD:$PWD/tests/diagnostics"
export ADMIN_EMAIL= SMTP_HOST=
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=localhost \
    -addext subjectAltName=IP:127.0.0.1 -keyout "$scratch/key.pem" -out "$scratch/cert.pem"
uvicorn room_latency_probe:instrumented --host 127.0.0.1 --port 18258 --workers 1 \
    --ssl-keyfile "$scratch/key.pem" --ssl-certfile "$scratch/cert.pem" \
    --no-proxy-headers --ws-max-size 8388608 --no-access-log --log-level warning &
probe_pid=$!
until curl -fsS --cacert "$scratch/cert.pem" "$BASE_URL/healthz" >/dev/null 2>&1; do
    kill -0 "$probe_pid" || break
    sleep 1
done
for profile in mixed weak variable; do
    python tests/diagnostics/network_burst.py --fixture "$scratch" --ca "$scratch/cert.pem" \
        --profile "$profile" --seed 17 --warm --assist auto --report "$scratch/$profile.json" || break
done
kill -TERM "$probe_pid"
wait "$probe_pid" || :
```

冷连接对照用 `--measure` 替代 `--warm --assist auto`。每批默认十场，先打开页面，再同步请求配对码、等待两秒、同步验证并翻十二轮。`ready` 从提交到收到已授权首帧，`turn` 到放映端收到对应已提交页码，`ack` 另等手机主连接收到提交确认。这里不计图片解码、真实屏幕和扫码时间。每轮核对操作编号、版本和页码，清理时选择不保存，失败也会写入报告。报告只含耗时、计数和错误类别。只保留报告，测试结束后清理临时证书、登录令牌和测试库。

真实公网验收独立使用显式的 `--live-gallery https://slides.example.org`，请替换为你有权测试的隔离环境。只使用合成的公开样稿，使用匿名临时场次。按授权选用本机回环的 HTTP CONNECT 出口端口 `--pc`、`--phone`，至少指定一端。`--stage --stagger 0.65` 将建房和签发邀请放在直连的准备阶段，错开建房，所有配对和翻页仍走各自的出网线路并同步发起。端口仅用于测试客户端，程序不会创建代理或修改服务器。请同时核对服务端的连接来源数量，域名回流不足以证明走过不同公网。每次使用新的报告文件路径。

做同批交叉对照时，使用 `--warm --assist on --crossover`，场数和轮数均取偶数。配对后等两端的备用连接都握手成功。全程保留两条连接，每轮一半的房间只用主连接发令和接收页码，另一半复制同一操作并采纳先到的页码，下一轮互换。比较 `primary_turn` 与 `assisted_turn`。这只衡量连接就绪后采用副本的效果，不含备用连接的握手开销。再用 `--warm --assist auto` 复测自然启用时的首翻与后续翻页。

`python tests/diagnostics/network_report_browser.py --chromium /path/to/chromium` 在独立本地临时库验证手机触摸入口、测量期间不翻页、备用连接先到、计时更新、旧帧去重及上行故障恢复。切网测试覆盖旧连接恢复、短时间连续中断、单次点击未送达、已提交但确认丢失及连续点击。只有第一条未送达的独立翻页允许带相同编号补发一次。可加 `--shots` 指向已有截图目录。`paired_bootstrap_browser.py` 还会单独拦住播放器脚本，确认提前显示的配对表单保留输入且不重复申请口令。

## 比较入口

比较 Apache 时另起只监听回环的测试虚拟主机，复制部署模板中的 WebSocket 代理参数，把后端设为测试服务。使用临时 TLS 证书，把服务的 `BASE_URL` 设为此 HTTPS 入口，同时让客户端 `--origin` 使用该地址。对照时将 `--url` 分别设为直连的 HTTP 地址和 Apache 的 HTTPS 地址，通过 `--ca` 指定测试证书。交替重复两种连接，以分离宿主负载变化和入口差异。

`client-*.json` 和 `stages.json` 使用同一主机的单调时钟。它们记录客户端发令、ASGI 收包、资格检查、房间锁、线程排队、SQLite 写锁及提交、广播、ACK 与播放端收包的时刻。客户端有可能在发送协程恢复前已收到 ACK。服务器另以 50 毫秒周期测量事件循环延迟，连续延迟超过 200 毫秒时记录主线程的函数名和行号。只有测试启动器启用这些探针。

回收时先停止本次启动的测试服务及独立代理。若中途退出，可以在同一 shell 执行 `kill "$probe_pid"`。保留所需的测量 JSON 后，执行 `rm -r -- "$scratch"` 删除本次临时目录，它包含测试数据库、短期测试会话及原始测量。若另行生成了测试证书，同时清理该测试证书和私钥。

## 复测手机触摸到投影画面变化

用专用测试账号上传一份 12 页 PDF，各页中央依次为红、蓝、红、蓝。等待转换完成，从文件详情页地址取出文稿 ID。诊断程序在同一台机器上启动两个独立 Chromium，一个模拟手机触摸，另一个采集投影画面。标准输入读取测试账号的短期会话值。运行环境需具备 Chromium、平台依赖和 `websockets`。

```sh
python tests/diagnostics/visible_latency_browser.py --site "$BASE_URL" --deck "$DECK_ID" \
    --output "$scratch/frames.json" --rounds 2 --latency 0 140 --check-meter < "$SESSION_FILE"
```

每次配对后从第一页连续翻到最后一页。每个样本记录触摸释放至放映端收到页码、以及触摸释放至 Chromium 首次合成目标颜色画面的时间。140 毫秒场景在放映端浏览器上模拟网络延迟，吞吐量为每秒 2 MiB。两轮测试交换网络条件的先后顺序。程序使用“不保存”结束测试放映。可选的 `--check-meter` 另行在这两个测试浏览器中延迟测量回执，验证窗口、真实全屏以及红色警示恢复后的显示规则。

2026-12-03 经 NAS 正式 HTTPS 入口复测，同一份 12 页 PDF，每个版本在每种网络条件下各测 22 次。表中为毫秒，中位数 / p95。两台 Chromium 进程与 NAS 同机，通过局域网地址访问正式域名。两次测试期间宿主负载有所变化。

| 触摸释放到目标页首帧 | 升级前 | 升级后 |
| --- | ---: | ---: |
| 局域网 | 278 / 1938 | 72 / 3240 |
| 放映端模拟 140 毫秒延迟 | 165 / 860 | 154 / 1029 |

局域网中，放映端收到目标页码至首帧的中位数从 138 降至 48 毫秒。升级后仍出现过一次 3.21 秒才收到目标页码、一次已收到页码又过 4.53 秒才采集到目标画面的样本。浏览器合成帧与实际屏幕发光有差异，手机公网和物理设备需要另测。

## NAS 上数据库写回与翻页延迟

2026-12-03 在 NAS 数据卷上用独立数据库、一个 Uvicorn worker 和部署同款 Apache TLS/WebSocket 反代复测。同一台主机上的客户端真实完成验证码配对、接收状态和回执。每轮分别走反代单场、直连十场、反代十场两批、直连十场，每场通过 `--steps 18` 实际切页。先测原策略，测试写入排队和定时写回候选后，再复测原策略并连续测两轮分批后台写回；下表中每种方案各有 1,476 条指令。测量从控制端发帧到放映端收到对应新页码，公网传输和屏幕绘制需另行测量。

| 场景 | 每种方案样本数 | 原策略 p50 / p95（毫秒） | 分批后台写回 p50 / p95（毫秒） |
| --- | ---: | ---: | ---: |
| 反代单场后续翻页 | 34 | 4.8 / 8.2 | 4.6 / 11.7 |
| 反代十场首次翻页 | 40 | 34.6 / 150.4 | 30.4 / 142.4 |
| 反代十场后续翻页 | 680 | 26.5 / 146.2 | 26.2 / 117.6 |
| 直连十场首次翻页 | 40 | 28.7 / 101.5 | 24.8 / 57.5 |
| 直连十场后续翻页 | 680 | 25.6 / 146.7 | 22.5 / 105.5 |

原策略中一次 4.26 秒的反代翻页在 SQLite 提交阶段用时 4.25 秒。分批后台写回的两轮反代各 340 次后续翻页，p95 分别为 118 和 114 毫秒，最慢 345 毫秒。直连时仍有一轮的十条指令一起等待约 1.4 秒。将各房间写入统一排队会使单个慢提交阻塞其他房间；每秒有变动就直接做检查点，反代后续翻页 p95 为 152 毫秒。两种候选均未采用。

12 月 3 日的版本在常规进度或配对事务提交后查看 WAL 计数，至少积累 256 个待写回页才执行被动检查点，保留 4,096 页自动检查点。12 月 26 日的版本将私有场次的进度与配对连接复用。满足 256 页门槛后，优先等到空闲 1.25 秒再被动写回，最多推迟约 15 秒。积压达到 4,096 页便不再等待，该连接仍有 16,384 页自动检查点。笔迹和归档沿用原有同步设置，所有操作提交后再广播。便携助手及较旧 SQLite 继续使用原策略。

## 复测弱网、缩略图和离线放映

下列脚本使用临时测试数据，需安装 Chromium、应用依赖及 websockets。从项目根目录运行，每次只启动一项双端测试。

```sh
export PYTHONPATH="$PWD:$PWD/tests/diagnostics"
python tests/diagnostics/workspace_browser.py
python tests/diagnostics/display_posters_browser.py
python tests/diagnostics/ink_sync_browser.py
python tests/diagnostics/offline_discard.py
python tests/diagnostics/prepared_browser.py
```

最后一项需要 Python 3.11 或更新版本，浏览器必须报告在线。可以使用 Docker 的 internal 网络，保留网卡并隔离外网。它在成功准备本机放映包后暂停测试服务的响应，验证刷新时的首图、离线翻页、恢复同步以及收到 403 后停止加载。请勿使用无网卡的 `--network none` 执行这一项。

在转换器镜像中，可用 `PYTHONPATH=. python tests/diagnostics/renderer_modes.py /tmp/simple.pptx` 检查静态内容识别。输入一份无动画、包含标准母版和版式的临时课件。脚本只在临时目录生成带有自动动画、母版动画、转场或动图标记的变体。

## 公式转换回归

在 NAS 项目根目录运行以下命令。测试仅在内存临时目录内创建两份合成文稿，无需账号、网络或真实用户文件。

```sh
docker run --rm -i --network none --read-only --user 10001:10001 \
    --tmpfs /tmp:size=512m,mode=1777 --memory 1350m --cpus 1 --pids-limit 96 \
    --cap-drop ALL --security-opt no-new-privileges -e PYTHONPATH=/app \
    local/mujian-converter:1.0.0-beta.1 python -B - < tests/diagnostics/equation_previews.py
```

测试覆盖静态和含动画的文件、图片填充和组合中的图片、普通文本、原生分式、隐藏页、动画目标、失效引用与外链过滤。它还检查转换后的实际像素和清单，确认原件未变，静态文件仍可去重。数学组件需与镜像中的 LibreOffice 核心版本一致。

## 开放平台的端到端复测

在专门的测试应用上启用讲稿，按 [SDK 快速开始](../../sdk/README.md) 设置 MUJIAN_URL、MUJIAN_APP_ID、MUJIAN_ORIGIN 和 MUJIAN_SECRET_FILE。在项目根目录使用 Python 3.11 以上虚拟环境执行。

```sh
python -m pip install 'httpx>=0.27,<1' 'websockets>=15,<17'
PYTHONPATH="$PWD/sdk/python" python tests/diagnostics/integration_rooms.py --rooms 1
PYTHONPATH="$PWD/sdk/python" python tests/diagnostics/integration_rooms.py --rooms 10 --rounds 3 --turns 8
```

工具根据当前应用的空闲场次检查容量，最多并发 10 场。每次创建一份新的三页合成稿，以独立的屏幕和手机会话验证入口、配对码、讲稿、页码、版本和手机确认。各阶段用屏障同时开始，输出毫秒的 P50、P95、最大值和超过 500 毫秒的次数。screen 截止到放映端收到首个 WebSocket 状态，首张图片的下载与渲染另算。脚本选择不保存，最后按本次生成的文稿标识撤销，会在应用中留下调用统计。请在测试环境或空闲时运行，避免占用真实放映场次。

## 用 Chromium 跑界面回归

在独立 Linux 测试环境安装根目录的 Python 依赖、`httpx==0.28.1`、`playwright==1.55.0`、Chromium 及中文字体。以下命令从完整源码根目录执行。用普通用户运行浏览器。每个脚本自建合成数据和回环服务，双端测试需要同时启动两个 Chromium 进程组。以下双端脚本使用 `/usr/bin/chromium`。

```sh
(
  set -eu
  export PYTHONPATH="$PWD:$PWD/tests/diagnostics"
  export PYTHONDONTWRITEBYTECODE=1 ADMIN_EMAIL= SMTP_HOST=
  python tests/diagnostics/overview_browser.py
  python tests/diagnostics/upload_browser.py
  python tests/diagnostics/public_browser.py
  python tests/diagnostics/ink_sync_browser.py
)
```

练习页使用固定的本机端口 8082。先确认此端口空闲。以下流程不需要站点账号或用户提供的演示文稿。只在临时目录生成合成页面和会话，结束后关闭本次启动的进程。测试后可移除该临时目录。

```sh
(
  set -eu
  umask 077
  scratch=$(mktemp -d)
  export PYTHONPATH="$PWD:$PWD/tests/diagnostics" PYTHONDONTWRITEBYTECODE=1
  export DATA_DIR="$scratch/data" WORK_DIR="$scratch/work" BASE_URL=http://127.0.0.1:8082
  export PRACTICE_FIXTURE=1 ADMIN_EMAIL= SMTP_HOST= CHROMIUM_PATH=/usr/bin/chromium
  mkdir "$DATA_DIR" "$WORK_DIR"
  python tests/diagnostics/practice_fixture.py
  python -m uvicorn app:app --host 127.0.0.1 --port 8082 --no-access-log --no-proxy-headers &
  server=$!
  trap 'kill "$server" 2>/dev/null || true' EXIT
  for i in $(seq 1 60); do
    kill -0 "$server"
    if curl -fsS "$BASE_URL/healthz" >/dev/null 2>&1; then break; fi
    sleep 1
  done
  kill -0 "$server"
  curl -fsS "$BASE_URL/healthz" >/dev/null
  python tests/diagnostics/practice_browser.py
)
```

练习回归覆盖桌面和手机视图、横竖屏、隐藏页、计时、未保存退出、加载中断和重试。示例资料和会话只能用于本机临时测试，禁止把测试数据库或环境变量带入正式部署。
