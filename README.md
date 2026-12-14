<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/previews/databoat-logo.png">
    <img src="docs/images/databoat-logo.png" width="370" alt="DataBoat">
  </picture>
</h1>

<p align="center"><strong>An Extensible, Semantic-Powered AI Workbench for Enterprise Data Tasks</strong></p>

<p align="center"><a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-brightgreen.svg" alt="MIT License"></a></p>

DataBoat 用一套共享语义库支持报表迁移、智能问数和 HTML 报表生成。财务和 IT 确认字段含义、计算口径和适用范围后，三个应用都可以复用这些定义。

[使用手册](docs/USER_GUIDE.md) · [快速开始](#克隆后跑一遍) · [实验结果](#实验结果) · [系统架构](#系统架构) · [目录导航](#目录导航) · [数据库结构](docs/DATABASE_STRUCTURE.md) · [正式部署](deployment/README.md)

## 三个工作流

| 工作流 | 从哪里开始 | 交付物 |
| --- | --- | --- |
| Excel → HTML 报表 | 上传字段清单，核对数据来源，选择业务口径。 | HTML 报表、CSV 快照和验收记录 |
| 智能问数 | 用自然语言提问，系统在用户权限范围内执行只读查询。支持独立运行和飞书接入。 | 答案、查询结果和数据来源 |
| U8 → U9 报表迁移 | 上传 U8 CPT，系统将原有查询映射到 U9，生成候选报表供逐轮审核。 | 新 CPT、待确认项和审核记录 |

<details>
<summary>查看三个工作流的图解</summary>

#### Excel → HTML 报表

![从字段需求出发，审核字段映射和取数口径，再用只读快照生成交互式 HTML 报表](docs/images/workflows/html-reports.png)

#### 智能问数

![从自然语言问题中识别业务术语和范围，执行只读查询并返回结果与依据](docs/images/workflows/data-qa.png)

#### U8 → U9 报表迁移

![提取 U8 报表需求，映射 U9 数据源，生成查询并根据审核意见修订候选报表](docs/images/workflows/report-migration.png)

</details>

## 实验结果

启用语义库后，智能问数通过题数从 **13/21 提高到 21/21**，回答与复核的 Token 用量下降 **45.3%**。报表迁移的单次生成得分提高了 **12.70 个百分点**。

![检索、智能问数和报表迁移的三组对照实验，各行独立对比](docs/images/experiment-results.svg)

| 实验 | 对照结果 | 改进后 | 测试条件 |
| --- | ---: | ---: | --- |
| 口语问题检索 | 41/88 | **80/88** | 在同一候选集上，对比关键词优先和我们的方法（用 RRF 合并关键词与向量检索的排名），统计目标条目进入前三的次数 |
| 智能问数 | 13/21 | **21/21** | 相同问题、模型和评测规则，对比关闭和启用语义检索 |
| U8 → U9 单次迁移 | 35.06% | **47.76%** | 5 份报表，每种条件各独立生成 3 次，无重试，按报表等权平均 |

<details>
<summary>语义库对查询成本和迁移稳定性的影响</summary>

**智能问数**

两组均使用 Qwen3.8-Flash 和相同的管理员测试权限。关闭语义检索后，3 题答错、4 题无法判定、1 题的参考答案有歧义。答错的 3 题中，2 题选错了数量字段，1 题漏掉了业务关闭状态筛选。

| 21 题合计 | 关闭语义检索 | 启用语义检索 |
| --- | ---: | ---: |
| 实际执行的查询 | 61 | 33 |
| 回答与内部复核 Token | 1,587 万 | 868 万 |

**单次迁移**

两组使用相同的数据库结构信息和 GPT-6.1-Sol（低推理强度），U9 参考答案仅供评分。启用语义库后，Token 总量增加 14.01%。其中一份报表的参考行数在不同批次间发生变化。只看其余四份，平均得分从 30.41% 提高到 38.86%。

</details>

<details>
<summary>人工反馈如何改变迁移结果：5 份报表、41 个字段、14 个参数场景</summary>

R0 为初稿，R1–R4 为后续审核轮次。分数表示查询结果与参考值的匹配程度（%）。“沿用”表示保留上一版候选。

| 案例 | R0 | R1 | R2 | R3 | R4 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 002 | 17.14 | 80 | 0 | 100 | 沿用 |
| 003 | 14.44 | 100 | 沿用 | 沿用 | 沿用 |
| 005 | 100 | 沿用 | 不可比 | 100（新窗口） | 沿用 |
| 007 | 0 | 79.49 | 92.31 | 口径未决 | 100（有条件） |
| 009 | 86.67 | 100 | 沿用 | 沿用 | 沿用 |

- **002** 修复检索登记后，R1 重评为 80%。R2 因筛选条件错误降至 0%，R3 修正物料编码后，五个参数场景全部匹配。
- **007** 补齐采购分支和无税价计算，修正计划到货日期及备注后，得分升至 92.31%。R4 根据参考答案补充跨系统映射后达到 100%。
- **005** 参考数据窗口发生变化，R3 在新窗口重新核对了同一份报表。

</details>

## 系统架构

![DataBoat 架构：三个应用共享企业语义库和执行工具，经过核实的反馈按适用范围更新语义库](docs/images/system-architecture.png)

三个应用共享业务术语、来源映射和执行工具。新增应用可以复用这些能力，再定义自己的输入、核验步骤和交付格式。

### 企业语义库

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/previews/semantic-library.png">
    <img src="docs/images/semantic-library.png" width="900" alt="业务目录、U9 数据映射和报表定义关联到来源证据，并按版本记录知识的使用情况">
  </picture>
</p>

以应收账龄为例，财务确认从哪一天开始计算，IT 核对日期对应的字段和关联条件。语义库把这些定义与适用范围、来源和版本一起保存。应用按主题、范围和生效日期检索，并记录本次使用的版本。

### 任务与数据流

![系统架构](docs/diagrams/architecture.svg)

[查看图源（Mermaid）](docs/diagrams/architecture.mmd)

实线表示任务和交付流程，虚线表示各应用调用的共享能力。飞书网关负责接收消息、识别用户身份并返回查询结果。

### 反馈如何进入下一版

![反馈与版本迭代](docs/diagrams/review.svg)

[查看图源（Mermaid）](docs/diagrams/review.mmd)

每轮审核意见都关联到具体的报表版本。系统根据已确认的意见生成下一版，分别保存各版本的反馈和验收状态。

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

[数据库结构说明](docs/DATABASE_STRUCTURE.md)列出了应用表和示例数据源。本地演练结果保存在 `var/`，正式配置、凭据和审核记录存放在私有目录。

## 引用 DataBoat

如果你的研究使用了 DataBoat，可将以下 BibTeX 条目加入参考文献库，或[下载 citation.bib](citation.bib)。

```bibtex
@misc{databoat2026,
  author       = {{DataBoat contributors}},
  title        = {{DataBoat}: An Extensible, Semantic-Powered {AI} Workbench for Enterprise Data Tasks},
  year         = {2026},
  howpublished = {GitHub repository},
  url          = {https://github.com/sjtuziyezhishi/DataBoat-Public}
}
```

---

<p align="center">Copyright © 2026 DataBoat contributors</p>
