<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/previews/databoat-logo.png">
    <img src="docs/images/databoat-logo.png" width="370" alt="DataBoat">
  </picture>
</h1>

<p align="center"><strong>An Extensible, Semantic-Powered AI Workbench for Enterprise Data Tasks</strong></p>

DataBoat 面向企业报表迁移、新报表制作和智能问数。团队将字段含义、计算口径和适用范围保存在共享语义库里，三个工作流按各自的任务范围复用。使用人可以查看取数依据、确认业务口径，并在审核后继续迭代。

[使用手册](docs/USER_GUIDE.md) · [快速开始](#克隆后跑一遍) · [实验结果](#实验结果) · [系统架构](#系统架构) · [目录导航](#目录导航) · [数据库结构](docs/DATABASE_STRUCTURE.md) · [正式部署](deployment/README.md)

## 三个工作流

| 工作流 | 从哪里开始 | 交付物 |
| --- | --- | --- |
| Excel → HTML 报表 | 上传所需字段，核对来源表和物理列。存在已登记的冲突时，按可核验的选项确认口径并重新生成。 | HTML 报表、CSV 快照和验收记录 |
| 智能问数 | 使用自然语言提问，按已登记的身份、范围和查询契约只读取数。可独立执行，也可通过飞书网关接入受信问数后端。 | 问数答案、查询结果和来源回执 |
| U8 → U9 报表迁移 | 读取原 CPT 的数据集和参数，准备 U9 结构与业务证据，生成候选，再提交独立的审核轮次。 | 新 CPT、未决项和逐轮审核记录 |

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

在同一组 21 道业务问题上，启用语义库后，多答对了 **8 道题**，回答与内部复核消耗的 Token 减少了 **45.3%**。在报表迁移中，语义库也提高了单次生成的匹配得分，但消耗了更多 Token。

![检索、智能问数和报表迁移的三组对照实验，各行独立对比](docs/images/experiment-results.svg)

| 实验 | 对照结果 | 改进后 | 测试条件 |
| --- | ---: | ---: | --- |
| 口语问题检索 | 41/88 | **80/88** | 固定候选集，将关键词优先合并改为倒数排名融合（RRF），检查目标条目是否进入前三 |
| 智能问数 | 13/21 | **21/21** | 相同问题、模型和评测规则，对比关闭和启用语义检索 |
| U8 → U9 单次迁移 | 35.06% | **47.76%** | 5 份报表，每种条件各独立生成 3 次，无重试，按报表等权平均 |

<details>
<summary>语义库对查询成本和迁移稳定性的影响</summary>

**智能问数。** 两组均使用 Qwen3.8-Flash，在相同的管理员测试权限下保留字典查询、只读执行和答案复核。关闭语义检索时，3 题失败、4 题无法判定、1 题存在参考歧义。例如，两次回答选错了表示超量数量的字段，另一次遗漏了业务关闭状态筛选。

| 21 题合计 | 关闭语义检索 | 启用语义检索 |
| --- | ---: | ---: |
| 实际执行的查询 | 61 | 33 |
| 回答与内部复核 Token | 1,587 万 | 868 万 |
| 整批耗时（含评测） | 76 分 46 秒 | 45 分 16 秒 |

**单次迁移。** 两组采用相同的结构证据和单模型配置（GPT-6.1-Sol，低推理强度）。生成端看不到 U9 参考答案。启用语义库后，五份报表平均提高 **12.70 个百分点**，总 Token 从 2,106,332 增至 2,401,338（+14.01%）。其中一份报表的参考行数在不同重复间从 130 变为 129，同一次对照内仍保持配对。仅比较其余四份时，平均得分从 30.41% 提高到 38.86%。

</details>

<details>
<summary>人工反馈如何改变迁移结果：5 份报表、41 个字段、14 个参数场景</summary>

这组实验单独记录初稿（R0）和后续修订（R1–R4）。按查询结果与参考值的匹配情况打分，允许不同的 SQL 写法。表中使用实验归档编号，分数单位为 %。

| 案例 | R0 | R1 | R2 | R3 | R4 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 002 | 17.14 | 80 | 0 | 100 | 沿用 |
| 003 | 14.44 | 100 | 沿用 | 沿用 | 沿用 |
| 005 | 100 | 沿用 | 不可比 | 100（新窗口） | 沿用 |
| 007 | 0 | 79.49 | 92.31 | 口径未决 | 100（有条件） |
| 009 | 86.67 | 100 | 沿用 | 沿用 | 沿用 |

- **002** 的 R1 在修复检索登记后对同一候选重新评分。R2 的标识符和业务类型筛选出错，R3 修正物料编码后，五个参数场景都与参考结果一致。
- **007** 先补齐采购分支、关联条件和无税价计算，再修正计划到货日期和备注。R4 使用了由参考答案提示的跨系统映射规则，属于有条件匹配，不能当作独立盲测或客户验收。
- **005** 的参考数据窗口发生变化，R3 用同一候选重新核对。表中“沿用”表示保留已有候选，没有新增一次独立测试。

</details>

数据来自 DataBoat 项目论文第 5 章（图 5–6、表 5–1、5–4、5–5）和五案例归档。以上为项目实测汇总，公开仓库的合成示例用于演示流程，无法复现企业数据上的分数。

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

图中的 56 个主题、79 个数据对象、1,626 个映射列和 52 条报表定义来自论文案例。公开仓库提供[合成示例](examples/semantics/)，不包含企业原始数据。

### 任务与数据流

![系统架构](docs/diagrams/architecture.svg)

[查看图源（Mermaid）](docs/diagrams/architecture.mmd)

实线表示任务与交付方向，虚线表示执行期间复用的能力。飞书网关负责接收事件、映射身份和投递消息，按部署配置调用受信问数后端。迁移的只读执行核验按具体任务配置运行。

### 反馈如何进入下一版

![反馈与版本迭代](docs/diagrams/review.svg)

[查看图源（Mermaid）](docs/diagrams/review.mmd)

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
