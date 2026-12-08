# DataBoat

DataBoat 面向企业报表迁移、新报表制作和智能问数。团队将字段含义、计算口径和适用范围保存在共享语义库里，三个工作流按各自的任务范围复用。使用人可以查看取数依据、确认业务口径，并在审核后继续迭代。

[使用手册](docs/USER_GUIDE.md) · [快速开始](#克隆后跑一遍) · [系统架构](#系统架构) · [目录导航](#目录导航) · [数据库结构](docs/DATABASE_STRUCTURE.md) · [正式部署](deployment/README.md)

## 三个工作流

| 工作流 | 从哪里开始 | 交付物 |
| --- | --- | --- |
| Excel → HTML 报表 | 上传所需字段，核对来源表和物理列。存在已登记的冲突时，按可核验的选项确认口径并重新生成。 | HTML 报表、CSV 快照和验收记录 |
| 智能问数 | 使用自然语言提问，按已登记的身份、范围和查询契约只读取数。可独立执行，也可通过飞书网关接入受信问数后端。 | 问数答案、查询结果和来源回执 |
| U8 → U9 报表迁移 | 读取原 CPT 的数据集和参数，准备 U9 结构与业务证据，生成候选，再提交独立的审核轮次。 | 新 CPT、未决项和逐轮审核记录 |

## 系统架构

```mermaid
flowchart TB
    subgraph inputs["任务入口"]
        EXCEL["Excel 字段需求"]
        QUESTION["自然语言问题"]
        CPT["U8 CPT"]
    end

    subgraph applications["应用工作流"]
        PORTAL["HTML 工作台<br/>候选字段与人工标注"]
        QA["智能问数<br/>身份和已登记查询契约"]
        MIGRATION["CPT 迁移<br/>证据准备与候选生成"]
    end

    subgraph shared["共享能力"]
        EVIDENCE["注册目录与结构证据"]
        SEMANTICS["版本化语义库"]
        READONLY["只读查询校验与执行"]
    end

    subgraph deliverables["交付与核对"]
        HTML["HTML / CSV 快照"]
        ANSWER["问数结果与回执"]
        REVIEW["U9 CPT 与逐轮审核"]
    end

    EXCEL --> PORTAL
    QUESTION --> QA
    CPT --> MIGRATION
    PORTAL --> HTML
    QA --> ANSWER
    MIGRATION --> REVIEW
    PORTAL -.-> EVIDENCE
    MIGRATION -.-> EVIDENCE
    PORTAL -.-> SEMANTICS
    QA -.-> SEMANTICS
    MIGRATION -.-> SEMANTICS
    PORTAL -.-> READONLY
    QA -.-> READONLY
    MIGRATION -.-> READONLY

    classDef input fill:#E8F1FF,color:#163A64,stroke:#83A9D6
    classDef app fill:#E6F5EF,color:#154B3D,stroke:#69AB98
    classDef resource fill:#F0EDFA,color:#473771,stroke:#A492CD
    classDef result fill:#FFF4DB,color:#5C421C,stroke:#D5AE63
    class EXCEL,QUESTION,CPT input
    class PORTAL,QA,MIGRATION app
    class EVIDENCE,SEMANTICS,READONLY resource
    class HTML,ANSWER,REVIEW result
```

实线表示任务与交付方向，虚线表示执行期间复用的能力。飞书网关负责接收事件、映射身份和投递消息，按部署配置调用受信问数后端。迁移的只读执行核验按具体任务配置运行。

### 反馈如何进入下一版

```mermaid
flowchart LR
    DRAFT["生成候选与未决项"] --> REVIEW["人工核对当前版本"]
    REVIEW -->|确认| RELEASE["保存本版验收记录"]
    REVIEW -->|需修改| FEEDBACK["保存意见与候选指纹"]
    FEEDBACK --> NEXT["生成下一版"]
    NEXT --> DRAFT
    FEEDBACK -.->|明确且经复核的业务定义| KNOWLEDGE["按范围采用到语义库"]
```

候选、反馈和验收分别记录。下一版可使用上一版的明确意见，并保留自己的候选指纹与验收状态。

## 目录导航

| 目录 | 内容 |
| --- | --- |
| [`apps/`](apps/) | HTML、智能问数、CPT 迁移的应用入口 |
| [`core/`](core/) | 任务适配、语义库、注册来源及只读执行接口 |
| [`report_agent/`](report_agent/) | 证据准备、SQL 规划、CPT 迁移、工作台与审核实现 |
| [`integrations/`](integrations/) | 飞书网关、身份映射与问数后端适配 |
| [`scripts/`](scripts/README.md) | 启动、迁移、发布、诊断和验证命令 |
| [`examples/`](examples/) · [`deployment/`](deployment/README.md) | 合成配置、语义示例和部署说明 |
| [`tests/`](tests/) | 工作流与门禁回归，含合成数据夹具 |

## 克隆后跑一遍

使用 Python 3.11 或 3.12。飞书服务使用 Linux，网页脚本回归需要 Node.js。

```bash
git clone https://github.com/sjtuziyezhishi/DataBoat-Public.git
cd DataBoat-Public
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[dev,live]'
python -m pip install -r integrations/feishu_gateway/requirements.txt

python scripts/verify_unified_framework.py --output var/quickstart
python scripts/verify_review_lifecycle.py --output var/quickstart-review
python -m apps.data_qa --mock --question '列出演示订单'
(cd integrations/feishu_gateway && python -B mock_demo.py)
```

前两条验证命令需要新的输出目录。统一演练使用虚构订单、组织 `DEMO`、本地 SQLite 和固定的合成模型响应，预期返回 `html_ready`、`answered` 和 `candidate_generated`。查看 `var/quickstart/manifest.json` 可找到 HTML、CPT 和语义使用回执。审核演练核对三轮候选与意见的绑定和持久化。

## 示例语义库

[示例语义配置](examples/semantics/)提供一条虚构规则及其来源、组织、日期和字段范围。可独立导入、确认、检索。

```bash
mkdir -p var
python -m core.semantics --db var/example-knowledge.sqlite propose --entry examples/semantics/order-code.json
python -m core.semantics --db var/example-knowledge.sqlite approve --entry-id demo-order-code --reviewer 'Demo reviewer' --role it
python -m core.semantics --db var/example-knowledge.sqlite retrieve --context examples/semantics/context.json
```

预期命中 `demo-order-code`，示例口径要求保留订单编号中的连字符。正式运行时，按注册来源、组织、目录指纹和字段范围检索，另行配置已确认的业务定义适用范围。

## Benchmark 与部署

结果级 Benchmark 比较输出字段和值。等价的 SQL 写法可以得到相同分数。用 `python scripts/demo_report_benchmark.py --output var/benchmark-demo` 跑合成评分示例。

[部署手册](deployment/README.md)提供工作台、飞书网关、只读数据来源、模型和 CPT 审核所需的配置。所有服务使用部署者自己的账号、应用、只读数据源和语义库。

仓库提供[应用数据库定义与合成数据源结构](docs/DATABASE_STRUCTURE.md)。本地演练产物保存在 `var/`。正式配置、报表数据、人员映射、凭据及历史意见由部署者在私有运行目录管理。接入实际环境后，分别核对访问范围、真实取数、业务口径与交付结果。
