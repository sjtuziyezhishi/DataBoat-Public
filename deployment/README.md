# 部署通用 DataBoat

先按[快速开始](../README.md#克隆后跑一遍)安装及运行合成演练。把真实运行配置和持久化数据放在部署者控制的私有目录。以下命令从仓库根目录执行。

## Excel → HTML 工作台

复制[工作台配置模板](../examples/portal.example.json)到 `private/portal.json`。填写 `root`、注册索引和运行配置路径。团队使用时配置每位成员的角色与显示名称。密码记录由程序生成，把输出的 `salt` 和 `hash` 写入私有账号配置。

```bash
python -c 'from getpass import getpass; from report_agent.portal.server import password_record; import json; print(json.dumps(password_record(getpass("Password: "))))'
python scripts/serve_html_portal.py --config private/portal.json --check-config
python scripts/serve_html_portal.py --config private/portal.json --port 18871
```

配置模板采用本机回环地址。团队部署使用反向代理终止 HTTPS，将 `public_origin` 设为真实 HTTPS 根地址，并启用 `secure_cookies`。网页链路是上传 Excel、选择字段、保存标注、后台取数、查看 HTML 和提交验收。空结果、部分结果和最终验收分别记录。

## 独立问数与飞书

命令 `python -m apps.data_qa --job private/qa-job.json --live` 运行可信任务。参照[问数任务示例](../examples/data_qa/job.example.json)绑定管理员登记的身份及组织范围、冻结查询契约、参数、模型和持久化目录。语义配置引用自己的 SQLite 语义库和已登记的目录指纹。

飞书长连接入口在 [feishu_gateway](../integrations/feishu_gateway/)。先用 `mock_demo.py` 验证消息和任务队列，再创建自己的飞书应用、开启机器人、订阅单聊消息和卡片回调，并配置可见范围。静态演练使用虚构人员目录，正式映射由服务端配置。

```bash
python integrations/feishu_gateway/run.py --config private/feishu-service.json --credentials private/feishu-credentials.json --check
python integrations/feishu_gateway/run.py --config private/feishu-service.json --credentials private/feishu-credentials.json --service bot
```

从[飞书服务模板](../integrations/feishu_gateway/service.example.json)和[凭据结构示例](../examples/feishu/credentials.example.json)开始，实际应用凭据填写在独立的私有凭据文件。提供受信的兼容问数后端时，按接口选择 `backend-api` 或 `backend-multi`，填写 `BACKEND_API_CONFIG`。先检查运行环境和身份映射，再用试点应用验证。一个飞书应用和任务库由一个接收进程处理。

## U8 → U9 迁移与审核

使用 [CPT 生成任务示例](../examples/report-generation/job.example.json) 填写自己的原模板、文件指纹、结构证据、需求、目标连接和模型配置。通过 [审核发布示例](../examples/review-site/publish.example.json) 登记生成物与审核问题。

```bash
python scripts/generate_report.py --job private/migration-job.json --live
python scripts/publish_review.py --job private/review-job.json --start
```

后续审核生成独立的新版本，绑定该版候选和原反馈。只读 SQL Server 连接可参考[数据来源示例](../examples/database-profiles.example.json)。账号由管理员授予限定的 SELECT 权限。数据库配置和模型认证只在部署环境提供。
