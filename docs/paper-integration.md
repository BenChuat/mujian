# 在论文平台的组会模块接入幕间

本文使用虚构的组会标识，演示如何把幕间接到一个已有登录、组会成员与文稿权限的网站。组会网站以下称为 Paper。公开包只提供通用 SDK、合成数据示例和接入说明。Paper 的业务代码、部署地址、账号和应用密钥均由接入方管理。

## 界面约定

「开始演示」默认启动幕间。原先的本地演示保留在备用入口。没有权限时不发起放映。转换未完成、网络离线、应用配额已满或弹窗被拦截时，在原页面显示原因并提供本地演示。不要让用户在没有明确操作时自动切换文稿。

## 谁能保存什么

| 场景 | 结束及回看 |
| --- | --- |
| 只登录 Paper | 能演示、配对和临时批注。要保存时再引导绑定幕间 |
| 甲放映自己的稿件，已绑定 | 首次保存前展示大小和目标账号，经确认后存入甲的个人库。以后同一版只增加记录 |
| 乙放映甲的稿件，乙已绑定 | 可以保存自己的计时和批注，不能把甲的原件、页图和讲稿存进自己的库。再次查看原稿向 Paper 验权 |
| 乙的来源权限被撤销 | 不允许重新读取原稿。已保留的个人记录按实际授权范围展示 |
| 用户选择不保存 | 不创建个人记录 |

应用缓存与个人空间独立计算。不要根据相同邮箱自动绑定两个账号。Paper 自己的原稿下载权限仍由 Paper 控制。

## 后端顺序

1. 在「管理 → 开放平台」注册 Paper 的精确来源，设置应用容量、并发、讲稿与保存权限。把密钥放进 Paper 服务端的凭据文件，前端永远收不到应用密钥。
2. Paper 路由用现有会话与 CSRF 保护，查出不可复用的当前成员标识。根据组会、文稿与修订号重新确认权限。由数据库和受控存储决定原稿路径及作者，不信任客户端传来的路径、身份和权限。
3. 优先使用 Paper 已转换的逐页 PNG。原件可用于作者保存。若只有原件，传入 PPTX、PPT 或 PDF，并把转换状态反馈给用户。对他人演示，仅在有权演示且没有逐页图片时才按应用配置转换原件。
4. 生成短时启动地址，只交给已授权的浏览器。网页用 [JS 助手](../src/sdk/js/mujian.js) 保留点击手势。不要把启动凭据存入访问日志、分析工具或长期缓存。

下面是接入层示意，`member` 和 `revision` 都必须来自 Paper 服务端已授权的查询。可运行的例子见 [SDK 示例](../src/sdk/example/app.py)。

```python
def present(mj, member, revision):
    subject = "member-" + str(member.immutable_id)
    owner = "member-" + str(revision.owner_id)
    slides = [
        {"path": page.png, "title": page.title,
         "notes": page.notes if revision.may_read_notes else ""}
        for page in revision.pages
    ]
    doc = mj.prepare(
        external_id="meeting-" + str(revision.deck_id),
        version=str(revision.stable_version),
        owner=owner, title=revision.title,
        slides=slides, source=revision.original,
        include_original=(owner == subject or not slides),
    )
    if doc["status"] != "ready":
        return {"waiting": True}
    return mj.launch(
        doc["id"], subject, notes=revision.may_read_notes,
        save=revision.may_save_timing,
        return_path="/meetings/" + str(revision.meeting_id),
    )
```

若不同授权需要不同的讲稿内容，只有应用允许接收这些讲稿时才可传送。针对同一版复用完全相同的清单和指纹，使用启动选项控制展示范围。必须删减素材时为删减版使用独立版本标识，避免与完整资料共用缓存。

## 绑定、回看与撤销

按 [SDK 的账号约定](../src/sdk/README.md#账号与保存) 提供绑定、回调和回看入口。绑定请求与当前用户会话同时校验，回调及时清理 URL 片段。回看时先查验一次性凭证和当前成员的来源权限，重新准备完全匹配的文稿后再启动回放。演示者失权、文稿删除或版本撤回时调用撤销接口。页面顺序、图像或尺寸变化后不要把旧版批注强行套到新稿上。

上线前至少用两个合成账号验证作者首存、同版去重、他人只保存用时与批注、撤权后无法回看、选择不保存、解绑和本地备用入口。
