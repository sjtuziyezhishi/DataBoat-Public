# 命令入口

从仓库根目录执行以下命令。正式运行的配置和结果放在部署者的私有目录，合成示例输出到 Git 忽略的 `var/`。

| 用途 | 入口 |
| --- | --- |
| 启动 HTML 工作台 | [serve_html_portal.py](serve_html_portal.py) |
| 运行一个准备好的 HTML 任务 | [generate_html_report.py](generate_html_report.py) |
| 生成迁移后的 CPT | [generate_report.py](generate_report.py) |
| 发布或开启下一轮审核 | [publish_review.py](publish_review.py) |
| 查看或恢复已发布的审核服务 | [review_service.py](review_service.py) |
| 检查工作台现有报表 | [inspect_html_report.py](inspect_html_report.py) |
| 验证三个入口接入同一份语义库 | [verify_unified_framework.py](verify_unified_framework.py) |
| 演练一审、二审、三审 | [verify_review_lifecycle.py](verify_review_lifecycle.py) |
| 演示结果级 Benchmark | [demo_report_benchmark.py](demo_report_benchmark.py) |

应用命令见 [apps](../apps/)，语义库管理使用 `python -m core.semantics`，飞书网关从 [integrations/feishu_gateway](../integrations/feishu_gateway/) 启动。其余命令用于注册来源、构建证据、诊断、回放和实验；按各自的 `--help` 传入固定的注册配置与输入。
