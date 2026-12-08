# 共享问数入口

`python -m apps.data_qa --job /private/qa/job.json --live` 通过 `core.framework.run_qa` 调用共享语义库及确定性只读执行门禁。`--mock --question '你好'` 保留原有隔离桥接演示，明确标记未调用模型或 U9；共享问数不会调用或修改外部 `wenshu`。

当前支持自然问题加**管理员预先冻结的取数契约**。模型只能根据该契约生成 SQL 或返回缺口；不能更换来源、投影、范围、关联、分组或排序。新问题需要不同字段或口径时，应先通过报表的证据与确认流程形成新契约。自动发现任意问题的字段、建立新契约和多轮上下文理解尚未实现。`session_id` 当前用于所有权隔离，不会自动向模型追加历史问题。

任务文件是可信服务器配置，不能直接接受聊天用户上传的任务、runtime 或 contract。生产渠道必须先完成认证与服务器端映射，再选择允许的来源和契约；这个文件入口不构成飞书生产认证验收。

合成任务形状如下；路径可以相对任务文件，`runtime`、`query_contract`、`knowledge_request` 也可为内嵌 JSON 对象：

```json
{
  "question": "列出本公司订单号",
  "request_id": "request-1",
  "session_id": "session-1",
  "subject": "demo-user",
  "department_id": "pilot",
  "company_scope": "DEMO01",
  "runtime": "runtime.json",
  "query_contract": "frozen-contract.json",
  "parameters": {"org": "DEMO01"},
  "knowledge_request": "knowledge-request.json",
  "output": "private-results",
  "max_rows": 20,
  "model": {
    "workspace": "/private/model-workspace",
    "codex_home": "/private/codex-home",
    "name": "configured-model",
    "reasoning_effort": "low"
  }
}
```

`runtime` 延用已注册只读来源配置（`source_id`、`database`、`resources`、`profiles_file`、`profile_id`、`expected_address` 和可选已核验路由），另需管理员指定：

```json
{
  "qa_scope": {
    "subjects": ["demo-user"],
    "company_scope": "DEMO01",
    "department_id": "pilot",
    "scope_bindings": {"company_scope": "org"},
    "knowledge_scope": ["field:order_number"]
  }
}
```

`qa_scope` 的公司与部门必须等于任务的服务器身份映射值；`subject` 必须在名单中。`scope_bindings` 至少把 `company_scope` 绑定到一个契约参数，参数值必须等于服务器公司值，契约必须包含 `物理列 = @参数` 的必要谓词。若部门也限制物理行，应增加 `"department_id": "department"`，并在契约中固定对应过滤。未配置部门行过滤只表示部门参与身份及会话隔离，不代表已实施部门级数据行权限。

取数契约沿用报表执行的 `source_id`、`database`、`resources`、非凭据 `source_identity` 及指纹、`columns`、`parameters`、`source_expression`、`projection_expressions`、`required_predicates`、`required_joins`，以及实际适用的分组、排序、去重和业务 TOP。服务验证私有 runtime 来源身份、注册资源及参数后，SQL 再经同一 `core.execution.prepare_query`、`execute_query`。凭据及连接配置不进入模型；模型仅接收问题、白名单契约和适用知识投影。

`knowledge_request` 与报表使用同一个 `KnowledgeStore` 文件和检索语义：

```json
{
  "database": "/private/shared-knowledge.sqlite",
  "terms": ["order"],
  "source_id": "registered-source",
  "organization": "DEMO01",
  "schema_sha256": "<64位真实目录指纹>",
  "on_date": "2026-11-24",
  "scope": ["field:order_number"]
}
```

`source_id`、组织、目录指纹和知识范围必须匹配 runtime；目录指纹使用 runtime 的 `schema_sha256`，未提供时使用 `digest({"resources": runtime.resources})`，与既有报表知识接入约定一致。知识库相对路径按 knowledge-request 文件所在目录解析。只采用当前版本、日期及组织等条件匹配的已批准知识；撤销版本不再输入模型，内容冲突返回明确缺口。每次实际使用在原知识库记录 `used_at=qa:<request_id>` 的版本与指纹回执；知识命中不批准本次答案。

`output/qa.sqlite` 是私有持久记录。所有接入必须使用服务器固定的同一个目录，不能允许用户任意换目录避开幂等与会话所有权检查。请求绑定完整输入指纹、subject 和 session，调用前提交 running；完成请求原样返回保存结果，输入变化必须使用新请求编号。模型或查询失败、进程中断及未知结果均禁止自动重放；新编号也必须由管理员按原失败证据决定，不能作为客户端自动重试办法。会话不能跨 subject、公司或部门复用。

同一会话一次只允许一个未完成请求，检查与预留位于同一 SQLite 写事务中。其他请求编号返回 `session_busy`，不预留该请求、不调用模型或数据库；前一请求正常完成后可用原编号再次提交。不同会话可并行。进程中断留下的未完成记录需要管理员核查，不能换编号绕过；该限制不会把会话所有权机制解释为多轮历史理解。

结果保留类型化原值、真实执行时间、查询/参数/契约指纹及是否截断。传输预算为 1..5000 行，并多取一行识别截断；空结果与未执行分开。`pending`、`query_rejected`、`unknown_generation`、`unknown_execution` 和 `interrupted` 不伪造成功数据，`business_approved` 始终为 false。离线测试注入模型客户端和合成 fetcher；真实模型、数据库取数、飞书联调和业务验收应各自记录。
