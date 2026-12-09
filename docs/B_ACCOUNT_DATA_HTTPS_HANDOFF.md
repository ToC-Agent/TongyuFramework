# B：账号、数据与 HTTPS 本地交付记录

日期：2026-12-08。开发工作区：`/data1/arlab/TongyuFramework`。
目标运行工程为手册中的 `/root/Harness_Agent/TongyuFramework/brain`；本次没有登录或重启该环境，
没有操作在线账号数据库、替换 18762 服务或向 Windows 同步文件。

## 正式上线状态

外部检查使用 TLS 校验、`--noproxy '*'`，不携带任何凭据；早前北京时间 16:01 的结果：

| 地址 | 实际结果 | 验收预期 |
|---|---|---|
| `https://c-2128747457310965762.zzai.scnet.cn:58043/api/health` | 200；Brain 0.5.0，qwen4-max，account_password | 200 |
| 同 origin 的 `/api/auth/me` | 404，`Not Found` | 401 |

本会话后续重新检查：health 200，未认证 auth/me 401，空 JSON 登录请求 422；健康信息
仍报告 `qwen4-max`。基础鉴权检查已通过，真实调用和完整业务 API/SSE/WSS 仍待验收。
我们没有登录 SCNet，无法据此确认当前代理实现、持久性或源码是否已完整部署。
正式代理和持久进程配置见
[`deploy/https/README.md`](../deploy/https/README.md)。切换还需要指定操作者或已授权的
SCNet 开发身份、实际可写工作区和进程管理方式。不得据此共享管理员密码。

## 本次改动

| 文件 | 结果 |
|---|---|
| `brain/tongyu_brain/gateway.py` | 保持服务端 Token 决定账号；请求体/并发上限；模型等待队列有界；设备凭据校验先于 runtime 创建；公共管理路径拒绝普通账号；Uvicorn 请求日志脱敏 |
| `brain/tongyu_brain/accounts.py` | 每账号最多 20 个登录会话，超过时淘汰最早会话；用户名不赋予管理员权限 |
| `brain/tongyu_brain/platform.py` | 兼容旧表的增量迁移；输入/输出关联字段、状态、来源；C/D 内部事件记录；重启恢复未完成记录 |
| `brain/tongyu_brain/main.py` | 经继续指示合入最小接线：失败/取消即时记录输出；流式保留已收到的部分文本 |
| `brain/tongyu_brain/personal_export.py`、`redaction.py` | 个人 JSONL/JSON/CSV 流式导出、时段/任务/会话筛选、字段版本与凭据脱敏 |
| `brain/tongyu_brain/personal_library.py`、`document_parser.py` | TXT/MD/PDF/DOCX 上传、隔离解析、分块、来源引用；接入现有 library.search 和任务上下文 |
| `brain/tongyu_brain/personal_settings.py` | 个人反馈、偏好、记忆管理及默认关闭的训练同意标记 |
| `desktop/tongyu_desktop/client.py`、`connection.py`、`settings.py` | JSON/SSE/下载统一处理 401，清除失效 Token；保留瞬断时凭据；严格校验 HTTPS origin，不自动重发写操作；补充 macOS 系统钥匙串 |
| `desktop/tongyu_desktop/app.py`、`install-mac.sh`、`start-mac.sh`、`README-MAC.md` | 界面仅将凭据库提示改为系统通用名称；Mac 本机安装与 HTTPS 启动脚本；客户端源码包运行说明 |
| `deploy/https/` | 独立 Nginx 配置、systemd/logrotate 模板、切换/回滚和 Windows 验收步骤 |

`db.py`、`api.py` 未改动。本地保留的 `brain/patches/B-main-failure-output.patch` 是已合入
main.py 的独立审查差异，不随 PR 重复提交，当前源码不要重复应用。未建立账号角色或
管理员 HTTP 发布入口。

## 个人导出契约

`GET /api/workbench/export`，必须携带账号 Bearer；无账号参数可改变租户身份。

| 参数 | 约束 |
|---|---|
| `format` | `jsonl`（默认）、`json`、`csv` |
| `since` | 含时区的 ISO 8601，包含起点 |
| `until` | 含时区的 ISO 8601，不包含终点，须大于 since |
| `task_id` | 仅当前账号任务；不存在/其他账号返回 404 |
| `session_id` | 仅当前账号会话；不存在/其他账号返回 404 |

多个筛选条件取交集。按记录时间筛选；任务/记忆等快照使用创建时间，步骤使用首次步骤
事件时间，无该事件时回退任务创建时间。非对应任务或会话的数据不会混入筛选结果。

所有格式使用字段版本 2，包含 `schema_version`、`account_id`、`record_type`、`source`、
`timestamp`、`request_id`、`session_id`、`task_id`、`agent_id`、`step_id`、
`employee_version`、`status`、`data`。CSV 的 data 是 JSON 字符串；可能被电子表格当作
公式的标量加单引号转义。JSON 和 JSONL 也逐条生成，不把整个导出装入内存。

保留原六类 interaction_input、interaction_output、interaction_turn、task、employee_step、
trace，增加 event、library_note、memory、preference、feedback、consent。
缺失的关联字段为 null；员工版本来自执行时 roster 或生产者提供的快照，绝不拿当前版本
冒充历史版本。删除会话会清除对应交互和事件；删除资料会连带删除其来源块。

导出采用一份只读 SQLite 快照和表/字段白名单，不读取账号密码、登录令牌、设备凭据或
服务配置表。递归脱敏凭据字段以及常见 Bearer、Basic、API Key、口令赋值和私钥文本。
任意未标注的自由文本秘密无法可靠识别，因此不能把此导出直接当成已获跨用户训练授权
的数据集；个人导出与训练同意互相独立。

## C/D 轨迹接口

在持有当前账号 db 的服务端代码中调用 `platform.record_event`，没有允许客户端冒充
服务端工具事件的公开写入路由。例如：

```python
record_event(
    db, 'tool.completed', 'ok', source='tools.workspace',
    request_id=command_id, session_id=session_id, task_id=task_id,
    agent_id=agent_id, step_id=step_id, employee_version=captured_version,
    details={'tool': 'workspace.read_text', 'decision_summary': summary},
)
```

session/task/step 必须属于这份账号数据库；step 的员工也须匹配。单事件最大 64 KiB。
状态可用 received、running、ok、failed、cancelled、interrupted、incomplete、timeout、scheduled。
`record_input`、`record_output` 同样接受 task_id/agent_id/step_id/employee_version/source
关键字参数；原调用方式继续有效。输出是每 request_id 一条终态记录，重复写不覆盖已存
结果。失败和取消不保存成成功会话轮次，截断结果保留为 incomplete。

`decision_summary` 是决策摘要。只有模型 API 实际提供且允许保存的字段才能使用
`provider_reasoning`，同时必须提供 `provider` 和 `reasoning_storage_allowed=True`；不
满足时拒绝写入。C/D 仍需在其新增工具/规划实现中提供真实关联与版本信息，本次没有修改
他们负责的执行器。旧 trace、计划、工具事件继续导出。

## P1 资料与个人管理接口

| 接口 | 用法 |
|---|---|
| `POST /api/workbench/library/upload?filename=...` | 原始文件字节作为 body；TXT/MD/PDF/DOCX；无需 multipart |
| `GET /api/workbench/tools/library-search?q=...` | 返回片段、citation、source_url、页码/段落及字符位置 |
| `GET /api/workbench/library/{id}/chunks/{chunk_id}` | 读取当前账号引用原文；跨账号返回 404 |
| `GET/POST /api/workbench/memories` | 查询（q、limit）/创建；创建 body 为 content |
| `PUT/DELETE /api/workbench/memories/{id}` | 更新/删除本人记忆 |
| `GET /api/workbench/preferences` | 查询本人偏好 |
| `PUT/DELETE /api/workbench/preferences/{key}` | 设置 content/删除偏好 |
| `GET/PUT /api/workbench/feedback` | 查询/按 request_id 更新 rating（-1/0/1）、comment |
| `DELETE /api/workbench/feedback/{id}` | 删除本人反馈 |
| `GET/PUT /api/workbench/consent` | 查询/显式设置 training 布尔值，默认 false，可撤回 |

PDF 需在目标环境安装 `brain/requirements-library.txt`。缺依赖返回 503，不伪称已解析。
旧 `.doc`、扫描件 OCR、加密 PDF 尚不支持。文件最多 8 MiB、PDF 最多 100 页、提取文本
最多 2 MiB；每账号最多 500 份、总文本 32 MiB。解析在单独子进程进行，Linux 限制内存
512 MiB、CPU 8 秒、墙钟 12 秒；全进程最多两个解析。解析进程不继承模型凭据环境。

检索使用有来源的关键词分块，沿用现有 Harness 的检索增强上下文；没有宣称向量/语义
检索。原文本资料仍可检索。个人记忆/偏好提供管理 API，未自动注入所有模型提示。
训练同意标记不会触发聚合或训练任务。桌面原 JSONL 导出继续兼容；新的上传格式、筛选、
记忆等 UI 入口需 A 使用上述 API 接入，未擅改其界面或公共 api.py。

## 验证证据

测试均用临时账号目录和模拟模型，并指定 `TONGYU_ENV_FILE=/dev/null`。先在本机已有
环境验证，再在 `/tmp` 创建虚拟环境，按 brain/requirements.txt 和 requirements-library.txt
安装声明范围内的依赖验证；没有升级系统环境。

最终环境为 Python 3.12、FastAPI 0.165.2、Starlette 1.10.0、Uvicorn 0.56.0、HTTPX 0.29.0、
pydantic 2.9.0、websockets 15.0.1、pypdf 6.10.2。目标服务器实际虚拟环境仍须按手册
运行回归。

| 验证 | 结果 |
|---|---|
| Brain 全量 unittest | 40/40 通过，无跳过，28.452 秒 |
| Desktop unittest | 25/25 通过，无跳过；含 Windows/macOS 原生凭据库选择及隔离、拒绝时不回退测试 |
| 独立完整 Nginx 配置 `nginx -t` | 通过，本机 Nginx 1.18.0 |
| Nginx + 模拟 Brain 真实 socket 联调 | 通过；原环境和 requirements 临时环境均通过 |
| `git diff --check` | 通过 |

验证命令：

```bash
# 在 brain/ 执行
TONGYU_ENV_FILE=/dev/null python -B -m unittest discover -s tests -v
# 在 desktop/ 执行
python -B -m unittest discover -s tests -v
# 在仓库根执行；只启动临时 loopback 服务
python -B brain/diagnostics/proxy_smoke.py
git diff --check
```

代理脚本会测试 health/auth、方法/路径/请求体与
Bearer 转发、两账号隔离、SSE 首段提前到达、WebSocket 设备鉴权、流式 JSONL、退出后
Token 撤销及 access.log 无请求内容；自动停止自己启动的进程并清理临时数据。
`nginx -t` 已在本机独立前缀下成功，本机 nginx-light 没有 limit_conn/limit_req 模块，
配置使用兼容指令并把账号级限制放在 Brain。启动时系统默认 error.log 的权限提示不影响
该独立配置校验，运行日志路径使用独立前缀。

本地测试不能替代目标 SCNet 的 TLS/WSS/SSE 平台行为，也不能替代四名成员在 Windows
各自注册登录、个人导出和单次授权本地读取的最终验收。

## 用户实际联调反馈与 Mac 补充

用户通过 Mac 的 VS Code Remote SSH 转发 Linux 模拟服务 18761，并在浏览器实际登录、
执行任务。提供的轨迹包含 planner/reviewer 两个成功步骤和 task.succeeded。
随后用户反馈两个测试账号的任务列表隔离、跨账号任务读取/导出 404、个人导出账号范围、
虚构凭据脱敏检查全部通过。这是用户报告的模拟环境验收，不作为正式 SCNet 验收结果。

Mac 客户端 ZIP 为 `artifacts/TongyuDesktop-mac.zip`，仅含桌面 Python 源码、requirements、
两个启动/安装脚本和说明。未复制环境配置、数据、令牌、虚拟环境或日志。
生成包和交付差异保留本地并由 `.gitignore` 忽略；从源码执行 `python -B desktop/package_mac.py`
可重新生成客户端 ZIP 和 SHA256。PR 提交源码、测试与说明，不将运行中的测试账号数据入库。
脚本语法、在 Linux 上误执行时的拒绝提示已验证；凭据库测试使用模拟后端，未在 Linux 上
伪称访问过真实 macOS 钥匙串。Mac 图形界面、钥匙串和端到端流式/WSS 由用户本机验收。

用户随后在 Mac 下载、安装本客户端并连接默认正式 HTTPS 地址，依次反馈以下项目成功：
进入客户端、对话返回、单次授权文本文件 HTTP/WSS 往返、专家团任务 succeeded、个人
JSONL 导出并找到刚才的任务与执行记录。以上为用户反馈，未收集账号密码或导出全文。

尚未单独记录 SSE 首段到达时间，不能将“对话成功”扩展为完整流式/失败/截断验收。
用户继续在正式客户端退出第一个账号、注册并登录第二个账号，使用第一个账号任务 ID
执行查询，并反馈按步骤的拒绝检查成功（预期 404/找不到任务）。这验证了跨账号任务读取。
正式环境的跨账号导出拒绝、其他资源隔离、旧令牌撤销、无效设备令牌拒绝、
其他导出格式与筛选、四人并发、Mac 钥匙串自动登录仍须继续验收。模拟环境已经通过的
项目不自动迁移为正式环境的验收结论。当前服务及代理的持久运行方式仍由指定操作者确认。
