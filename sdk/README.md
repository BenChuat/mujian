# 幕间放映接入包 v1

由 **benchuat** 发起，来源为 [幕间官网](https://ppt.benchuat.cn:9696/)。免费非商业使用。对外发布修改版或将修改版作为在线服务提供须公开对应源码并保留来源。独立业务仅调用公开接口或使用未修改的 SDK，无须按本项目条款公开业务代码。商用须单独获得书面授权。详见同包 LICENSE 和 NOTICE。

把「开始演示」加到已登录的网站。网页只向本站请求一次性地址，应用密钥只保存在服务端。幕间负责展示窗口、二维码和配对码、手机遥控、演讲者视图、翻页、笔迹、橡皮、激光、缩放和计时。手机不需要登录。接入站负责验证用户、文稿版本和查看权限。

使用 JS 文件时请保留首部署名及许可。通过 `pip install ./python` 安装后，构建的 Python wheel 在发行元数据中附有同版 LICENSE 和 NOTICE。第三方集成不要将幕间应用密钥写入前端或示例。

## 先试本机示例

1. 从已部署的幕间管理后台进入「开放平台 → 接入应用」。示例的网站来源填 `http://localhost:18082`，复制应用编号和只显示一次的密钥。独立版默认幕间地址为 `http://127.0.0.1:18280`。
2. 把密钥保存到项目外仅本机服务账号可读的文件。密钥文件中只放密钥本身，末尾可有换行。在本目录创建 Python 3.10 或以上的虚拟环境。
3. 在已激活的虚拟环境运行以下命令。将路径和编号替换为实际值。

```sh
python -m pip install ./python -r example/requirements.txt
export MUJIAN_URL=http://127.0.0.1:18280
export MUJIAN_APP_ID=mj_REPLACE_ME
export MUJIAN_SECRET_FILE="$HOME/.mujian-example-key"
export MUJIAN_ORIGIN=http://localhost:18082
python -m uvicorn example.app:app --host 127.0.0.1 --port 18082 --no-access-log
```

打开 [本机示例](http://localhost:18082/) 点击「开始演示」。本机测试可以用另一浏览器窗口打开配对链接。远程手机需要能访问幕间的 HTTPS 地址，不能使用电脑的回环地址。示例使用两个合成的固定身份，仅供本机开发。上线前请接入网站自己的会话和权限系统。

- 默认用两张自动生成的 PNG 和两页讲稿。可设置 `DEMO_DECK=/absolute/path/file.pptx` 后重启，文件支持 PPTX、PPT、PDF。首次点击若提示转换中，等待后再次点击。
- 默认身份是作者。设置 `DEMO_ROLE=presenter` 后重启可体验放映别人的稿件。每个应用内，同一幕间账号只能关联一个来源账号，切换身份请使用不同的幕间账号或先解除绑定。
- 本机地址的域名与端口必须与登记值相同。接入真实网站时使用 HTTPS，反向代理须转发 WebSocket，上传上限至少覆盖单批请求。

## 服务端

`python/mujian_client.py` 依赖 httpx，提供同步客户端。每个服务进程复用一个实例，关闭服务时调用 `close()`。异步框架中放到线程池或同步路由。密钥文件优先于 `MUJIAN_SECRET` 环境变量。

```python
from mujian_client import Mujian

mj = Mujian.from_env()

# 先使用网站本身的登录会话检查文稿及本版访问权限。
doc = mj.prepare(
    external_id="meeting-28-revision-3", version="v1",
    owner="member-8", title="年度汇报",
    slides=[{"path": "/srv/slides/1.png", "title": "概览", "notes": "说明进度"},
            {"path": "/srv/slides/2.png", "title": "展望", "notes": "下一步"}],
)
# 当前操作用户和作者均从数据库获得。仅将返回的 url 和 expires_in 交给网页。
launch = mj.launch(doc["id"], "member-16", return_path="/meetings/28")
```

已有逐页图时优先用 PNG，可附带 `source="/srv/slides/full.pptx"` 供作者保存。对于非作者，传入相同的原件路径和 `include_original=False`，SDK 只上报原件校验值与大小。没有逐页图时省略 slides，传 source 即可排队转换。文件一旦入队，请在后台调用 `mj.wait(doc["id"])` 或定期调用 `mj.status(doc["id"])`，就绪后再调用 launch。避免让浏览器在一个请求中等待长时间转码。若生成期间登录、权限或文稿发生变化，必须重新校验。

应用编号、文稿 ID 和用户 ID 由服务端决定。使用不变且不重复分配的用户标识，不使用邮箱、昵称或登录口令。仅从受控目录解析文件路径，不接收浏览器上传的服务器路径、所有者或授权标志。支持多租户时在标识里加入租户范围。

## 前端

复制 `js/mujian.js` 到接入站，通过普通 script 标签引入。在用户点击时直接调用，保留浏览器开启新窗口的手势。服务器接口需要登录、CSRF 校验和文稿验权。

```js
button.onclick = async () => {
  try {
    await Mujian.present({
      origin: 'https://slides.example.org',
      source: '/api/my-site/present',
      headers: {'X-CSRF-Token': csrf},
      data: {meeting_id: 28, revision: 3},
      target: 'window'
    })
  } catch (error) {
    status.textContent = error.message
    localButton.hidden = false
  }
}
```

`source` 限同源，`origin` 是幕间地址。新窗口被阻止、网络不可用、配额已满或文稿尚未就绪时保留本地演示。使用 `target: "current"` 可在当前页打开。启动 URL 的片段是一次性凭证，有效期 60 秒。不要记录、预取或复用。由幕间直接提供放映和遥控页面，接入站无需持有 WebSocket 令牌。

## 账号与保存

| 情况 | 结果 |
| --- | --- |
| 仅登录接入站 | 可播放、配对和使用所有在线演示工具。结束时可选择放弃或先绑定 |
| 本人创建或上传且已绑定 | 结束时显示目标账号和容量，确认后保存这一版与本次记录。相同版本只新增记录 |
| 演示他人的稿件且已绑定 | 只存个人用时、批注及定位来源所需的标题、版本、页面摘要等元数据。原图、讲稿和原文件不会进入个人库 |
| 应用关闭保存或启动时传 `save=False` | 仅可临时放映 |
| 应用关闭讲稿或启动时传 `notes=False` | 隐藏讲稿，并禁止归档含讲稿的副本。可按授权保存计时和批注 |
| 选择不保存 | 立即清理本场临时状态，不创建个人库记录 |

### 绑定和解绑

接入方提供 `/mujian` 作为关联入口。用户点击绑定后，后端调用 `url, state, verifier = mj.authorize(subject)`，将 state 与 verifier 绑定到当前会话，最多保留 10 分钟。将用户引导到 url，用户需在幕间登录并明确同意。

回调固定为登记来源的 `/mujian/callback`。回调页从 URL 片段读取 `code`、`state` 或 `error=access_denied`，立即清除片段，以带 CSRF 的同源 POST 提交。后端校验当前身份与 state 后，使用 `mj.exchange(subject, code, verifier)` 完成 S256 校验。授权码 60 秒内单次有效。参考 example 的回调实现。拒绝、冲突和超时均保留原有绑定。

查询用 `mj.binding(subject)`，解除用 `mj.unlink(subject)`。用户也可从幕间「个人资料中的外部放映记录」管理绑定。解绑后独立副本及个人批注保留，回看他人原稿需恢复原关联。应用无法读取个人库内容或个人密码。

### 回看和撤销

幕间在 `/connections` 提供外部记录。用户请求回看时，浏览器跳到接入方的 `/mujian/review#一次性凭证`。清理片段后将其交给本站后端。调用 `mj.review(ticket, subject)` 取得 external_id 和 version，再按登录账号重新查验原稿。无权、已删除或无法确认身份时拒绝。凭证 180 秒有效。

验证通过后再 prepare 并调用 `mj.launch(doc["id"], subject, review=ticket)`。如果页面图片、顺序、可见性或尺寸发生变化，幕间拒绝套用旧批注。只改讲稿的版本可返回最新讲稿，回看页会提示已更新。已通过验证的访问窗口最长 10 分钟，绑定关系和应用权限逐次检查。

停用账号时调用 `mj.revoke(subject=...)`，删除稿件时用 `mj.revoke(external_id=...)`，修改后用 `mj.revoke(external_id=..., version=旧版本)`。失败时在来源站持久化重试。撤销针对当前凭证、临时场次或缓存。来源站须继续拒绝已失权的后续请求。已经确认入库的作者副本独立保留。

## 接口约定

[OpenAPI 3.1](openapi.json) 列出所有服务端接口。根路径为 `/api/integrations/v1`，HTTP 头为 `Authorization: Bearer <应用编号>.<应用密钥>`。使用 JSON，文件流除外。全程校验 TLS。请勿将密钥放入网页、浏览器存储、日志、查询参数或版本库。

1. `POST /documents` 提交清单。每个资源含字节数 size 和小写十六进制 sha256。相同应用、external_id、version 必须使用相同清单，包含标题、备注、作者和原件元数据。任何变更都换 version，页面集合变化时另设新的 external_id。单份清单不超过 4 MB，最多 600 页，单页 PNG 至多 16 MB，宽高各不超过 4096，像素总量不超过 850 万。原件至多 250 MB。
2. 用 `POST /documents/{key}/assets?pages=1,2` 依次拼接 missing 中缺少的原始二进制，以 `application/octet-stream` 发送。序号 0 是原件，1 至 N 是页图。单批最多 150 项、250 MB。并发遇到 409 时先 GET 文稿状态再补传，禁止覆盖。SDK 会自动分批。
3. `GET /documents/{key}` 返回 uploading、queued、processing、ready 或 failed。逐页图片完整即可放映，原件可延迟到作者准备时再同步。仅原件模式需要等待转码。
4. `POST /launches` 签发入口，return_path 只可填本站绝对路径。放映空闲 15 分钟或总时长 24 小时后结束。入口和活动会话只存在当前服务进程的内存中，重启后需要从接入网站重新开始。服务更新前请先结束并保存。同一应用最多 128 个未兑换入口，整站最多 2048 个，超过时返回 429。
5. `GET /usage` 返回应用单独统计的空间、预留、排队任务、绑定人数、正在放映数、近 24 小时调用和异常。调用与开场计数约每 2 秒批量更新，异常退出可能丢失尚未提交的统计。应用缓存默认保留 24 小时，未完成的上传可更早清理。个人正式存储按原文件大小计算配额，纯图片导入会生成带讲稿的 ZIP。缓存与个人空间分开核算，同时受站点磁盘上限保护。

常见失败包括 401 密钥无效、403 账号或应用无权、404 不存在、409 版本或状态冲突、410 凭证过期、413 配额或体积超限、422 输入格式错误、429 场次或队列已满、507 站点空间不足。用户界面应保留返回原站和备用入口，禁止自动切换到另一修订或自动保存。
