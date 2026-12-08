# 数据库结构

DataBoat 在运行时为任务、语义库、工作台和审核记录创建独立的本地 SQLite 存储。部署者通过自己的配置注册业务来源。仓库里的数据库材料是程序中的建表定义和一个虚构的 `Orders` 示例结构。

| 用途 | 数据表的定义 |
| --- | --- |
| 迁移运行、工件指纹和审批 | [迁移存储](../report_agent/storage/schema.py) |
| HTML 工作台任务与反馈 | [工作台存储](../report_agent/portal/store.py) |
| 问数请求与会话 | [问数应用](../apps/data_qa/service.py) |
| 语义条目、版本与适用范围 | [语义库](../core/semantics/store.py) |
| SQLite 数据源示例 | [schema.sql](../examples/database/schema.sql) |

初始化只有表结构的示例数据库：

```bash
mkdir -p var
sqlite3 var/example-orders.sqlite < examples/database/schema.sql
```

完整演练会在 `var/` 中生成虚构数据。运行方法见[快速开始](../README.md#克隆后跑一遍)。
