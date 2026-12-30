# 参与幕间开发

欢迎完善演示、排练、部署和平台集成。由 **benchuat** 维护，项目来源为[幕间官网](https://ppt.benchuat.cn:9696/)。提问题、交流想法和维护自己的分支无需签署贡献协议。

## 开始之前

1. 阅读 [LICENSE](../LICENSE)、[NOTICE](../src/NOTICE) 和[品牌使用说明](../docs/BRAND.md)。本项目仅免费许可非商业用途。向他人发布或在线提供修改版时须公开对应源码，保留来源及改动说明。
2. 主线保留今后单独商业授权的可能。提交代码、文档、界面或其他作品前请读[贡献许可协议](../docs/CONTRIBUTOR_AGREEMENT.md)。你保留原作权利。主线合并需要每位有权授权的提交者另行确认所列贡献范围及再许可权。组织贡献须获得必要授权。
3. 大的协议、数据库、架构或交互变化，建议先用合成示例说明场景、改动范围与兼容方式。涉及安全或隐私的报告按 [SECURITY.md](SECURITY.md) 私下处理。

## 独立开发环境

请使用全新目录和全新数据卷。不要在已有部署目录运行测试。最简单的体验路径是按[部署说明](../src/standalone/README.md)在本机初始化测试站，保持默认的回环监听。与其他实例同机时分开 Compose 项目名、镜像前缀、端口与数据卷。测试勿连接真实邮箱、账号、日志、演示文稿或生产服务。

阅读[结构说明](../docs/architecture.md)找到相关模块。Web 和队列的测试使用 Python 3.13。从仓库根目录执行下面的命令。后续开发和测试均在 `src/` 目录内进行，无需先创建管理员。

```sh
(
  set -eu
  cd src
  umask 077
  sandbox=$(mktemp -d)
  python3.13 -m venv "$sandbox/venv"
  . "$sandbox/venv/bin/activate"
  python -m pip install -r requirements.txt httpx==0.28.1
  mkdir "$sandbox/data" "$sandbox/work"
  export DATA_DIR="$sandbox/data" WORK_DIR="$sandbox/work"
  export BASE_URL=https://localhost ADMIN_EMAIL= SMTP_HOST= PYTHONDONTWRITEBYTECODE=1
  python -B -m unittest discover -s tests -v
)
```

测试结束后可以移除本次创建的临时目录。真实放映、网络模拟和浏览器回归脚本独立运行。测试前核对各脚本的参数及目标地址，优先使用隔离的回环实例。

## 按改动范围验证

| 改动 | 建议覆盖 |
| --- | --- |
| 放映和配对 | 手机、电脑、同机窗口，配对撤销、重连、翻页、笔迹、结束不保存。性能基线见[十场测试](../src/tests/diagnostics/README.md) |
| 账号和可见范围 | 未登录、普通用户、文稿作者、管理员分别验证。再检查关闭注册、邮件、公共作品时的入口和服务端权限 |
| 网页 | 键盘操作、窄屏、横屏、减少动画设置、加载与失败状态。提交使用合成资料的截图 |
| 转换器 | 在独立转换环境执行 `tests/diagnostics/equation_previews.py` 及 `pdf_render.py`，核实公式、隐藏页、宽高比、批注导出 |
| 服务器和数据 | 全新安装、已有实例再次启动、独立备份与空卷恢复。不要在原卷上验证恢复 |
| 移动端 | 按 [Android 指南](../src/android/README.md) 构建测试包。检查官方站、自建站、切换账号、无相机权限及无网络练习 |
| 离线和接入 | 按 [Windows 说明](../src/windows/README.md) 与 [SDK 示例](../src/sdk/README.md) 验证。权限与版本变化见[组会接入](../docs/paper-integration.md) |

修改网页放映引擎时，在 `renderer/` 使用 Node.js 与 npm 执行 `npm ci --ignore-scripts --no-audit --no-fund` 和 `npm run build`，同时提交入口、依赖锁和重新生成的 `static/vendor/ppt-viewer.js`。请勿直接修改压缩文件。新增依赖或素材须更新[第三方声明](../src/THIRD_PARTY_NOTICES.md)，保留原许可及所需的源码获取方式。

## 提交检查

- 控制每次提交的主题和范围。说明行为变化、迁移或回退做法、已执行测试和未覆盖的环境。
- 新增或删除文件时，逐项复核并更新 `tools/source-files.txt`。部署所需文件另查 `standalone/files.txt`、容器构建文件及 `bridge/distribution.py`。如更改项目许可或署名，同步核对仓库根目录、`src/` 和 `src/sdk/python/` 中的许可副本。在干净的已提交版本上执行[本地发布检查](../docs/releasing.md)。
- 绝不提交真实环境配置、令牌、私钥、日志、用户资料、个人离线放映包或真实 PPT。复核截图、压缩文件内容和暂存差异。忽略规则不能清除历史泄漏。
- 在拉取请求中列明第三方来源，每位授权人使用[贡献许可协议](../docs/CONTRIBUTOR_AGREEMENT.md)末尾的声明确认该次提交。范围变化时补充确认。维护者核实并私下留存授权证据后再合并。
