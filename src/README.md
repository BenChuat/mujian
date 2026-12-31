# 幕间开发目录

[项目首页](../README.md) · [部署指南](standalone/README.md) · [运行测试](../.github/CONTRIBUTING.md) · [文档索引](../docs/README.md)

这里是应用的工作目录，包含 `compose.yaml`。从仓库根目录进入 `src/` 后即可执行开发和安装命令。从 Releases 下载的自托管包已经把这一层展开，解压后直接进入含 `compose.yaml` 的目录。

| 想做什么 | 从这里开始 |
| --- | --- |
| 在 NAS 上安装 | [首次安装和升级](standalone/README.md) · [反向代理](standalone/nginx.conf.example) |
| 了解浏览器放映和遥控 | [页面模板](templates) · [前端脚本](static) · [放映会话](rooms.py) · [手机发起放映](casting) |
| 开发练习与转换 | [排练计时](rehearsal.py) · [节奏计划和历史对比](casting/pace.py) · [转换任务](worker.py) · [渲染和导出](renderer) |
| 开发客户端 | [Android 原生控制器](android/README.md) · [Windows 离线包](windows/README.md) |
| 接入已有网站 | [SDK 与示例](sdk/README.md) · [服务端接口](bridge) |
| 验证或发布 | [双端与网络测试](tests/diagnostics/README.md) · [发布指南](../docs/releasing.md) |

[软件许可](LICENSE) · [署名](NOTICE) · [第三方声明](THIRD_PARTY_NOTICES.md)
