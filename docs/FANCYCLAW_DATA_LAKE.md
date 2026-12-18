# Tongyu 账号数据转换与入湖

将 Tongyu Brain 已保存的数据转换为 FancyClaw v2.3 的七表结构，按账号发布并完整读回核验。
同时提供历史 JSONL 快照转换命令和持续发布服务；后者自动发现现有及以后注册的账号，
定期处理工作台新增数据及已保存的外部智能体调用。转换和发布本身不调用模型，不修改源数据，
也不启动训练或生成评测分数。

## 当前状态和边界

2026-12-17 的部署包括历史快照、外部调用持续归档和七表持续发布：

- `mengfei` 截至 2026-12-11 的冻结导出共 88 条源记录，已按契约转换，
  上传 111 条去重暂存事件，并发布 7 张账号独立的规范表。
  三张有数据的表分别为训练样本 6 行、运行事实 15 行、运行指标 2 行；
  其余四张表按实际来源保持为空。七表结构和完整字段均已通过 Trino 与数据湖业务 API 读回核验。
- 202 上的持续接入已扩展到全部现有账号及以后注册的账号。默认策略自动发现账号，
  `mengfei` 保留原落表，其他账号使用 `silver.tongyu_accounts_agent_calls_v1`，
  每行携带账号标识；调用记录与查询权限仍由 Tongyu 账号网关隔离。
- 本次对 `demouser`、`mengfei`、`owner`、`sunjin`、`wangjingyi` 分别冻结已有工作台数据，
  共 18,269 条脱敏源记录，转换为 793 行规范数据，使用独立的日期与账号前缀发布。
  每账号七张表，共 35 张；没有来源的反馈和评测表保持为空。
- `tongyu-fancyclaw-live.service` 已在 202 上部署并启用开机启动。
  五个现有账号另有各自固定的七张持续更新表，共 35 张；原有日期前缀历史表保留。
  新注册账号首次使用产生数据库后，后台自动创建该账号七表并同步，后续新增数据继续更新，
  无需修改账号名单、手工导出或重启服务。页面“规范数据同步”展示最近一批的核验结果。

外部调用入口当前开放的智能体为“简单聊天流”。它产生的调用级记录自动归档至 Silver，
并由持续发布服务生成运行事实和日指标；内部模型用量与费用未知时保持 NULL，不作为训练样本。
其他外部智能体、智能体中台自身页面直接发起的调用，以及智能体反向查询数据湖，尚未接入。
Tongyu 自身工作台已保存的数据也进入持续七表发布，不局限于外部调用。

最终完成状态以实际读回核验为准。持续服务通过私有服务端配置重新获取、续期网页和
Trino 的 SSO 会话，不依赖浏览器打开或手工拷贝 cookie；离线命令仍支持私有 cookie 文件。
连接后会检查当前用户、字段契约和完整暂存批次，再写入专属表。

数据湖的通用 `split` 组件只生成脚本；调度成功不代表实际写表，网页立即执行 SQL
和 PySpark 接口仅支持只读处理。使用下方 Trino 发布命令，或者在已授权 Spark
环境执行生成的三个 SQL 脚本，再运行 `verify`。代码合并不能代替发布和核验。

旧的 `diagnostics.fancyclaw_publish --action publish` 遇到服务器明确返回“全是空转桩”时会报错，并保存
`publication-blocker.json`。其他情况下，它的返回值也仅表示提交了流水线；最终完成状态
以 `verify` 生成的 `verification.json` 中的 `upload_completed` 为准。

## 数据约定

- 同一批次只接受一个账号；源文件 SHA-256 标识冻结快照，样本 ID 和重试事件 ID 可复现。
- 同一会话或任务整体划入训练或测试集合；存在明确评测来源的会话不进入训练和测试。
  小批次可能全部落入训练集合，不为填满测试表重新划分数据。
- 对话使用实际保存的轮次；任务的指令与最终结果标记为任务级重建，不冒充完整模型提示。
- 缺失的推理内容、费用和评测分数保留 NULL；未采集的指标有对应状态，不用零冒充缺失。
  原生运营事实按终态模型调用尝试统计，包括失败后的重试；外部调用按智能体调用统计，
  使用独立 channel，并在来源记录中说明粒度，无法推断内部模型重试次数。
  没有评测来源时两张评测表为空。
- 源记录和常见凭据字段经过脱敏。自由文本仍可能包含业务数据，输出文件不随代码提交。
- `fancyclaw_schema.json` 保存 2026-12-11 的实际表结构：运行事实为 49 列，含新增费用字段；
  训练/测试的 `implicit_negative_flag` 为 VARCHAR，评测案例的 `reserved_final` 为 BOOLEAN。
  平台变更字段后需先更新契约；最终校验会检查列名、顺序和类型。

## 执行方式

以下命令从仓库根目录开始，使用已安装 `brain/requirements.txt` 的 Python 环境。
`/path/to/source.jsonl` 是已有的账号导出；输出目录必须不存在。

### 只读导出全部账号的历史快照

在拥有 Brain 数据目录读取权限的服务器执行：

```bash
cd brain
python -m diagnostics.fancyclaw_accounts \
  --accounts-root /private/path/brain/data/accounts \
  --output /private/path/frozen-accounts
```

此命令不初始化或迁移数据库，以只读 SQLite 事务分别冻结每个账号的工作台导出表：
输入、对话轮次、输出、任务、执行步骤和追踪事件。不导出账号口令、令牌或设备凭据表。
先脱敏再写文件，清单记录源文件 SHA-256、账号、记录类型、数量和快照起止时间。
没有数据库的账号只登记状态，不创建源数据库。输出目录权限为 `0700`、数据文件为 `0600`。
不同账号的快照时间独立，不声称是跨库的同一事务。

逐个账号转换清单中的 JSONL，使用独立的 `tongyu_u<账号ID前20位>_<日期>` 前缀。
不要合并不同账号的输入。既有已发布快照保留，新的历史批次使用新前缀。

### 转换与暂存上传

```bash
python -m tongyu_brain.fancyclaw_export \
  --input /path/to/source.jsonl \
  --output ../artifacts/fancyclaw-account
python -m diagnostics.fancyclaw_publish \
  --bundle ../artifacts/fancyclaw-account \
  --prefix tongyu_account \
  --action prepare
```

`prepare` 只生成本地计划、暂存请求和 `publish-gold.sql`、`publish-ops.sql`、
`publish-eval.sql`，不访问数据湖。使用独立的 `tongyu_<account>` 前缀；例如
`tongyu_account` 对应暂存表 `silver.tongyu_account_import_v1` 和
`gold.tongyu_account_train_samples_v1` 等七张结果表。
Spark SQL 使用配置好的 `dl` Iceberg catalog，Trino 查询使用 `iceberg` catalog。
已有 `ds_*` 表仅用于读取空表结构，写入只针对指定账号前缀的结果表。
`INSERT OVERWRITE` 将这些结果表替换为当前快照，因此一个前缀应由单个快照发布流程管理。

Trino 发布前，先通过有效的网页 SSO 会话上传暂存：

```bash
python -m diagnostics.fancyclaw_publish \
  --bundle ../artifacts/fancyclaw-account \
  --prefix tongyu_account \
  --origin http://your-data-lake-host:port \
  --cookies /private/path/lake-cookies.json \
  --action stage
```

`stage` 将请求按 UTF-8 实际字节数分批，默认每批不超过 4 MiB、20,000 条事件；
超大的单条事件在上传前拒绝。每批保存请求哈希和接收回执，重试仍使用冻结的事件 ID。
网页 CLI 接口只确认进入暂存队列，数据湖后台异步消费；工具最多等待 30 分钟并检查
指定表、批次的实际总数和唯一事件数，不调用全局“消费入湖”接口。
超时后保留未完成状态，可用同一冻结快照重试，不能据接收回执宣布成功。

### 通过 Trino 发布七表

`diagnostics.fancyclaw_trino_publish` 使用已授权 Trino 网关的独立私有 cookie 文件
（权限 `0600`），以及与 SSO 登录一致的用户名。以下命令在 `brain/` 下运行：

```bash
python -m diagnostics.fancyclaw_trino_publish \
  --bundle ../artifacts/fancyclaw-account \
  --prefix tongyu_account \
  --trino-origin https://your-trino-host \
  --trino-user YOUR_USER \
  --cookies /private/path/trino-cookies.json \
  --action publish
```

发布前逐条比对暂存事件的 ID、账号、批次、记录类型和完整内容，并核对七张模板表的
列名、顺序和类型。入湖事件信封的 `event_time` 在当前服务中按 UTC 存储且可能截去
小数秒；预检查会单独报告这个差异。最终表取值来自严格比对的 `record_payload`，
不会使用这个经过截断的信封时间替换原始字段。
暂存超过 5,000 条时按事件 ID 分页完整核验，每页 1,000 条；末页内容差异同样会阻止发布。

工具只创建指定前缀的表，保留 DATE、微秒时间戳及分区定义，不复制公共模板表的存储路径。
已有表内容完全一致时跳过，正确结构的空表允许补写，其他差异会在写入前阻断。
无来源的评测、反馈或测试表仍按契约建为空表，不生成虚假数据。

每个前缀应由一个发布流程管理。本机文件锁阻止同一 bundle 并发执行；跨主机或不同
bundle 的前缀所有权需由部署方保证。每条 DDL/DML 的查询 ID 与状态保存在
`trino-publication/`；HTTP 断开导致结果未知时停止，不自动重发写入。先在 Trino 中确认
原查询结果，再处理对应的本地回执。已完成发布的重复运行会核对并跳过七张表。

`trino-verification.json` 保存 Trino 读回结果。再运行下方旧工具的 `--action verify`，
可通过网页业务 API 独立核对同一批次。七表结构和全部字段均一致、暂存事件唯一性满足
要求时，`verification.json` 中 `upload_completed` 才为 `true`。

Trino 连接按[官方客户端协议](https://trino.io/docs/current/develop/client-protocol.html)
读取全部结果页并检查终态错误；SQL 表属性遵循
[Iceberg connector](https://trino.io/docs/current/connector/iceberg.html) 文档。

### 旧的调度提交与 Spark 执行方式

如需通过已授权的数据湖网页会话上传暂存数据，准备一个私有 JSON cookie 文件，
内容是 cookie 对象数组，每个对象含 `name`、`value`、`domain`、`path`。
会话过期需先重新登录；口令和 cookie 不写入代码或流水线定义。

```bash
python -m diagnostics.fancyclaw_publish \
  --bundle ../artifacts/fancyclaw-account \
  --prefix tongyu_account \
  --origin http://your-data-lake-host:port \
  --cookies /private/path/lake-cookies.json \
  --action publish
```

暂存请求包含脱敏源记录和转换结果，单批上限为 20,000 条事件、10 MiB。
同一冻结快照重复上传使用相同事件 ID；暂存被拒绝时不提交流水线。
不要因命令报出最终写表阻塞而反复创建流水线；先检查暂存回执，再由维护人执行
对应批次的三个 SQL 文件。**SQL 的实际 Spark 执行需要数据湖环境，尚未作为本地测试的一部分验证。**

维护人执行完成后，使用相同快照、前缀和有效会话验收：

```bash
python -m diagnostics.fancyclaw_publish \
  --bundle ../artifacts/fancyclaw-account \
  --prefix tongyu_account \
  --origin http://your-data-lake-host:port \
  --cookies /private/path/lake-cookies.json \
  --action verify
```

`verify` 检查七张结果表的实际列名、顺序、类型、行数和每行所有字段，包括 NULL 与时间戳，
并检查暂存批次总数及事件 ID 唯一性。表不存在、内容不同或结构不同均不能通过。
当前单表全量比对支持少于 5,000 行；达到上限时拒绝报告成功，需要扩展分页核验。

## 离线回归

```bash
cd brain
python -m unittest discover -s tests -p 'test_fancyclaw*.py' -v
```

测试使用人工构造的临时数据和模拟数据湖，不携带真实账号凭据，也不会触发在线写入。

## 智能体中台调用结果入湖联调

`diagnostics.agent_platform_lake` 用于第一阶段的单向联调：读取目录、调用一个公开的文本智能体、
保存完整调用记录、上传独立 Silver 表，再按会话 ID 和事件 ID 读回核对。
它记录的是一次外部智能体调用，未知的内部模型用量和费用保持空值；联调数据标记为不可训练，
不据此宣布 FancyClaw 七表发布完成。该工具不提供智能体反向查询数据湖的能力。

目录密钥通过环境变量 `CATALOG_KEY` 提供，只发送到目录接口。以下命令在 `brain/` 下执行：

```bash
python -m diagnostics.agent_platform_lake \
  --directory ../artifacts/agent-platform-call-01 \
  --agent-origin http://192.168.100.202:32670 \
  --agent-id f5b7de28-e072-4680-ab9b-fe4c671de2e3 \
  --account-id YOUR_ACCOUNT_ID \
  --message '请只回答：接口联调成功。' \
  --prefix tongyu_account \
  --lake-cookies /private/path/lake-cookies.json
```

每次 `run` 使用新目录；已有目录会在调用前拒绝，以免重复触发模型。
目录在请求前原子创建，`attempt.json` 保留会话标识；调用结果未知时先核对服务端会话状态，
不自动重发推理请求。
成功响应先保存为 `invocation.json` 和固定的 `staging-request.json`。
上传失败后，使用同一目录及 `--action upload` 重试，只上传，不再调用智能体。
`--action verify` 则只查询验证。`verification.json` 中 `all_fields_match: true`
才表示读回的完整内容、哈希、账号、智能体、会话及事件关联字段均一致；接收回执不能代替它。

通过 SSH 转发访问时，把 `--agent-origin` 指向本机转发端口，同时用
`--published-origin http://192.168.100.202:32670` 指定目录声明的源地址。
调用地址必须与这一已配置源地址及部署 ID 严格匹配，目录密钥不会转发到推理接口。
仅凭目录密钥不能调用需要额外鉴权且未公开调用地址的部署。

离线测试：`python -m unittest discover -s tests -p 'test_agent_platform_lake.py' -v`。

## 持续自动接入外部智能体

`tongyu_brain.agent_platform_sync` 在 Tongyu 网关的生命周期中运行持久化队列。
在 `/agent-platform` 使用现有 Tongyu 账号登录、选择已开放的智能体并提交问题后，
服务依次保存请求、调用智能体、保存脱敏结果、上传独立 Silver 表、读回核验完整内容。
页面分别展示调用状态和入湖状态，最近调用保留请求、会话、追踪与入湖事件编号。
这一入口不依赖操作人员执行导出脚本，也不依赖浏览器持续打开。
页面使用 Tongyu 账号登录。账号或密码错误会提示检查登录信息；会话真正失效时，
页面停止轮询并返回登录表单，同一账号重新登录后可继续查看原有调用记录。

部署范围为 202 上全部 Tongyu 账号（包括以后注册的账号）和“简单聊天流”，入口为
[Tongyu 外部智能体](http://192.168.100.202:18760/agent-platform)。
只有经由该入口或对应 `/api/agent-platform/calls` API 发起的外部调用进入此队列。
原有 Tongyu 对话、平台自身页面发起的调用不由此队列采集；
原有 Tongyu 自动归档保持独立。其他智能体需要逐个核对请求契约后加入显式名单。

### 服务配置

在 `TONGYU_ACCOUNTS_DIR` 根目录放置 `external-agent-platform.json`，权限必须为 `0600`，
且不能是符号链接。`default_account_policy` 应用于全部未单独覆盖的现有及未来账号，
`accounts` 支持零个或多个账号专属覆盖，账号 ID 来自现有 AccountRegistry。
省略默认策略时，仍可按显式账号名单运行，兼容原单账号配置。
以下是占位示例，真实密钥通过部署环境单独提供，不提交到仓库：

```json
{
  "enabled": true,
  "agent_origin": "http://agent-platform-host:32670",
  "catalog_key": "REPLACE_WITH_DIRECTORY_KEY",
  "lake_origin": "http://data-lake-host:31986",
  "lake_agent_token": "agt_REPLACE_WITH_SCOPED_TOKEN",
  "lake_query_key": "dlk_REPLACE_WITH_READ_ONLY_KEY",
  "default_account_policy": {
    "prefix": "tongyu_accounts",
    "agents": ["f5b7de28-e072-4680-ab9b-fe4c671de2e3"]
  },
  "accounts": {}
}
```

上传令牌绑定 source `tongyu-agent-platform`，写入目标只开放
默认与各覆盖策略实际使用的 `silver.<prefix>_agent_calls_v1`，单批上限为 1 MiB。
当前部署只授权 `silver.tongyu_accounts_agent_calls_v1` 和原有
`silver.tongyu_mengfei_agent_calls_v1` 两个确切目标，不需要新增账号时扩大令牌权限。
查询使用另一枚仅具有 `dataset:read` scope 的 API Key。
两者只在服务端使用，目录密钥也不发送给调用接口或浏览器。
未配置时队列不会访问外部服务，未开放账号的调用 API 返回 403。

队列随现有 `tongyu-brain.service` 启动；服务必须使用单个 Uvicorn worker，
以保证只有一个调用与投递执行器。部署时先备份当前网关文件，按现有版本保留其他安装钩子，
增加 `install(app, db, auth)` 与 `install_gateway(app, registry)` 两处安装调用。
本次 202 部署沿用已启用开机启动的 systemd 服务，未改动原有归档配置。
执行器每轮重新读取账号注册表，最多并行处理四个账号，单账号异常不会终止其他账号的处理；
写入共享目标时串行提交入湖请求。新增账号不需要修改配置或重启。

登录后可通过 `GET /api/agent-platform/status` 检查本账号是否开启及实际落表。
接口只返回当前账号，不提供其他账号清单或内容。管理员在服务器上可使用
`account_coverage(registry)` 检查覆盖清单；它不对外开放为跨账号 HTTP 查询接口。

### 重试、追溯和验收

每个请求携带客户端生成的 32 位十六进制 `request_id`。同账号、同编号和同输入返回已有记录；
同编号但输入不同返回 409。会话 ID 由账号与请求 ID 派生，账号不能通过请求体切换。
请求及投递状态保存在该账号已有 SQLite 数据库的独立 `external_agent_calls` 表中。

调用只执行一次。调用超时或重启造成的未知结果保留为 `unknown`，不会自动重新调用模型。
已保存的入湖事件内容和 ID 固定，网络失败只重试上传或查询；服务重启后继续处理未完成投递。
读回完整内容、哈希、账号、智能体、会话、追踪与事件编号均匹配后才标记 `verified`。
读回存在差异时标记 `blocked`，不会显示入湖核验成功。
服务停机后未完成的调用不会被重放，已排队但尚未调用的请求会继续执行。

验收时从页面发起一条真实调用，等待“调用成功 · 已入湖并核验”，再用页面中的事件编号查询：

```sql
SELECT event_id, account_id, agent_id, session_id, trace_id,
       payload_sha256, record_payload
FROM iceberg.silver.tongyu_mengfei_agent_calls_v1
WHERE event_id = 'REPLACE_WITH_EVENT_ID'
  AND account_id = 'REPLACE_WITH_ACCOUNT_ID';
```

其他账号将表名替换为 `iceberg.silver.tongyu_accounts_agent_calls_v1`。
Tongyu 用户只访问账号隔离的调用 API；湖端读写凭据保存在服务端，不发送给用户。
验收还应使用新注册账号登录，检查自动开启、真实调用入湖，并确认读取其他账号的
请求返回 404、请求体伪造 `account_id` 返回 422。测试账号在验收后撤销登录凭据并停用。

再次提交同一 `request_id` 应返回同一会话和事件；数据湖中应只有一行。
本队列保存调用级记录，内部模型用量与费用未知时仍为 NULL，记录不进入训练集。
已保存的调用随后由下方独立服务自动纳入该账号的七表批次。
它不提供智能体反向读取数据湖的能力。

回归命令：`python -m unittest discover -s tests -p 'test_agent_platform*.py' -v`。

## 全账号七表持续发布

`tongyu_brain.fancyclaw_sync` 通过只读 SQLite 事务读取每个账号的工作台数据，
以及已保存完整结果的 `external_agent_calls`。每轮重新发现账号，账号之间分别冻结快照。
无新增或修改时不写表；有变化时更新受影响的日期分区，再逐列、逐行、多重集比对七张结果表。
没有反馈或评测来源时对应表为空；训练/测试仍保持会话级稳定划分，明确评测来源会从训练集中排除。

持续表使用完整 32 位账号 ID，例如：

```text
gold.tongyu_u<32位账号ID>_live_train_samples_v1
gold.tongyu_u<32位账号ID>_live_test_samples_v1
ops.tongyu_u<32位账号ID>_live_feedback_cases_v1
ops.tongyu_u<32位账号ID>_live_run_facts_v1
ops.tongyu_u<32位账号ID>_live_run_metrics_v1
eval.tongyu_u<32位账号ID>_live_eval_cases_v1
eval.tongyu_u<32位账号ID>_live_judge_scores_v1
```

`silver.tongyu_fancyclaw_live_rows_v1` 保存变更分区的转换行及每批发布回执。
源工作台导出表、原生自动归档游标、外部调用 Silver 归档、历史冻结表分别保留。
外部调用只有运营事实和日指标，不把接口消息伪装成模型训练上下文。

### 配置和部署

在账号根目录创建私有普通文件 `fancyclaw-live.json`（目录 `0700`、文件 `0600`），
以下均为占位值，实际凭据只在服务器保存：

```json
{
  "accounts_root": "/private/path/brain/data/accounts",
  "identity_origin": "http://identity-host:31881",
  "lake_origin": "http://data-lake-host:31986",
  "trino_origin": "http://trino-host:31941",
  "username": "REPLACE_WITH_AUTHORISED_USER",
  "password": "REPLACE_WITH_SERVICE_PASSWORD",
  "interval_seconds": 60,
  "verify_interval_seconds": 600
}
```

服务使用该身份访问已授权的数据湖。SSO 登录只向配置的身份服务登录地址提交口令，
限制重定向源地址，保留隐藏 CSRF 字段；cookie 仅存在进程内存，过期或服务重启后重新认证。
凭据不传给浏览器、不保存到回执或流水线。权限或字段契约改变时保留未完成状态并重试，
不会将无法核验的数据标为成功。

仓库中的 `deploy/tongyu-fancyclaw-live.service` 对应 202 的实际部署路径。
其他主机需调整 `User`、Python、工作目录和配置路径。安装后执行：

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now tongyu-fancyclaw-live.service
systemctl is-active tongyu-fancyclaw-live.service
```

Brain 需要安装 `main.py` 中的 `install_fancyclaw_status(app, db, auth)` 状态查询钩子。
发布进程与网关分开运行；服务直接访问公网数据湖，不依赖操作人员电脑的 SSH 转发。
当前每轮完成后间隔 60 秒再次扫描，实际延迟还包括转换、写表和核验时间。
没有数据库的新账号等首次使用后开始处理，不为空账号创建源库。

### 分区更新、故障恢复和验收

每账号仅由这个服务管理固定的 live 命名空间。本机进程锁阻止重复启动；
不要在另一台主机同时运行相同账号目录和目标表的发布器。
源内容哈希、转换策略与字段契约共同标识快照；变更批次还串联上一批次，
因此源内容从 A 变为 B 再恢复 A 时不会复用旧暂存行，未变更轮询继续保留原批次。
原样保留未变化记录的来源信息；
延迟反馈、评测来源变化和源记录删除会重新计算对应的旧日期。

工作区任务和明确标记为私有的聊天不进入规范数据导出。导出器识别
`[PRIVATE_WORKSPACE]` 任务前缀、工作区工具轨迹和 `lake_plain=false`，并排除
关联任务、会话和请求记录；历史上没有这些标记的普通记录沿用原策略。
此边界不代表模型执行服务不接收用户为完成任务提交的附件内容。

每张表的受影响日期通过一条 [Iceberg MERGE](https://trino.io/docs/current/sql/merge.html)
原子替换，其他日期不变；源操作身份用于保留字段值恰好相同的多次调用。
日指标按账号和日期使用固定身份。重试不会重复累加样本或日指标。
七张表之间没有跨表事务；只有七表全部核验且发布回执精确读回后，账号批次才标记完成。
需要一致批次的消费者应以成功回执为准，避免在 `publishing` 时读取跨表组合。

状态位于账号根目录旁的 `fancyclaw-live/<账号ID>/`，权限为目录 `0700`、文件 `0600`。
`pending.json` 冻结正在执行的批次和每条写入的查询身份，`committed.json` 保存已核验快照。
请求断开时先查询原执行状态；尚在运行则等待，结果已成功则跳过。
确认无活动查询并经过等待后，只能重放同一冻结批次的幂等操作。
未完成批次先恢复，之后才接受更新的源快照，不会因重启跳过数据。
只读核验固定 Iceberg 快照后按每页 1,000 行读取全部数据，不受 5,000 行总数上限影响。

登录 `/agent-platform` 可查看“规范数据同步”，该卡片表示**最近一批**状态及成功核验时间，
与某次外部调用的 Silver 投递状态分别显示。也可携带 Tongyu bearer token 请求
`GET /api/fancyclaw/status`；接口只返回已认证账号的状态、目标表和行数，不接受切换账号参数。
`waiting` 表示尚未首批处理，`publishing` 表示更新中，`retrying` 表示未完成且后台将重试，
`verified` 表示最近一批七表已全部读回匹配。服务心跳异常也会在页面显示。

验收应分别验证新注册账号首次产生数据、同账号第二次新增数据、原有账号新增数据，
等待批次变化后独立通过数据湖业务 API 比对七表结构及完整字段，并检查重启和空轮询不增加重复行。
本次部署的脱敏验收回执保存在交付包的 `fancyclaw-continuous-20261217/`。

回归命令：`python -m unittest discover -s tests -p 'test_fancyclaw_sync.py' -v`。
