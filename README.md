# Tongyu 四人协同开发使用手册

**统一开发基线：Brain V0.5.0 + Desktop UI V0.5.1**

适用环境：Windows 10/11、Python 3.11、VS Code。云端：现有 SCNet Ubuntu Brain。无需 Docker。

Mac 用户请看 [Mac 客户端运行说明](README-MAC.md)：在 Mac 本机安装/启动客户端，Linux
继续运行 Brain。已补充 macOS 钥匙串支持；Mac 图形界面及原生钥匙串仍需本机验收。

本工程将原始 V0.5.0 框架和 V0.5.1 界面补丁合并，保留原业务接口、数据库结构、安装脚本及测试；不包含真实账号、数据库、API Key、SSH 密码、虚拟环境和运行日志。无需再次单独安装界面补丁。Brain 与 Desktop 使用统一账号：每个人注册自己的 Tongyu 账号，公共专家、专家团、Agent Harness 和模型服务共享，个人会话、任务、资料、凭据及轨迹隔离。

## 1. 负责人：分发与旧目录清理

将 `TongyuFramework_Team_v0.5.1.zip` 发给四位成员即可。压缩包内部已经包含唯一的 `README.md`，不必另外发送旧工程或补丁。如果正式开发已开始，先将成员独有修改合并进基线，不要用本原始合并包覆盖其工作。

负责人原 `D:\Tongyu` 目录处理建议：

| 目录 | 用途 | 处理 |
|---|---|---|
| `TongyuFramework` | 当前正式客户端及开发工程 | 保留 |
| `TongyuDesktop` | 旧版客户端，可能提供新版复用的 `.venv` | 先保留；独立环境验证成功后再归档/删除 |
| `TongyuTeam` | V0.4.0 旧开发框架 | 确认无独有源码、配置、测试数据库后可归档/删除 |
| `TongyuUI_v0.5.1` | 已合并的界面补丁 | 确认实际 app.py 已合并、保留 ZIP 后可归档/删除 |

以上只是 Windows 目录的建议，不要据此删除 SCNet 上的旧版、迁移备份、正式账号数据库或 `.env`。不能从目录截图确认你本地是否存在额外修改，删除前由负责人检查。

### 1.1 检查界面补丁是否已合并

退出当前客户端后，在 PowerShell 中执行：

```powershell
$root = 'D:\Tongyu\TongyuFramework'
$patch = 'D:\Tongyu\TongyuUI_v0.5.1'
Get-FileHash "$root\desktop\tongyu_desktop\app.py"
Get-FileHash "$patch\desktop\tongyu_desktop\app.py"
```

两者 SHA256 相同，说明当前文件与原补丁一致。若不同，可能尚未合并，也可能已有新修改；先比较代码，不要直接覆盖。主窗口应显示 UI 0.5.1。

### 1.2 将负责人的桌面依赖迁入当前工程（可选，只为清理旧目录）

原启动脚本在未指定解释器时优先复用同级 `TongyuDesktop\.venv`。Windows 虚拟环境不应直接搬运目录，建议重新创建独立环境。此操作只影响本机，不影响 SCNet。

```powershell
Set-Location D:\Tongyu\TongyuFramework -ErrorAction Stop
py -3.11 --version
py -3.11 -m venv desktop\.venv
if ($LASTEXITCODE -ne 0) { throw 'venv creation failed' }
$env:TONGYU_DESKTOP_PYTHON = "$PWD\desktop\.venv\Scripts\python.exe"
& $env:TONGYU_DESKTOP_PYTHON -m pip --isolated install --timeout 120 --retries 5 --index-url https://pypi.tuna.tsinghua.edu.cn/simple -r desktop\requirements.txt
if ($LASTEXITCODE -ne 0) { throw 'desktop installation failed' }
.\install.bat
if ($LASTEXITCODE -ne 0) { throw 'verification failed' }
.\start.bat
```

`install.bat` 同时检查/安装本地 Brain 依赖。成功启动后检查对话、专家页面，再关闭客户端。先将旧 `TongyuDesktop` 重命名为 `TongyuDesktop_archive`（确认该目录未存在），不要立即删除。打开**新的** PowerShell，确保没有旧的 `TONGYU_DESKTOP_PYTHON` 配置，再正常运行 `start.bat` 与 `dev.bat`（后者需本地开发服务运行），确认默认解释器为当前 `desktop\.venv`。全部正常、且已备份独有内容后才删除归档目录。旧版本如果含独立测试数据、配置或代码，应单独保留备份。不要把原旧目录 `.venv` 复制给其他人。

## 2. 成员首次安装

### 2.1 安装基础软件

- 安装 Python 3.11（Windows x64，建议包含 Python Launcher）。
- 安装 VS Code，推荐 Python 扩展；Git 用于团队版本管理（可选但推荐）。
- 打开 Windows PowerShell，执行 `py -3.11 --version`，应显示 Python 3.11.x。

将统一 ZIP 解压到 `D:\Tongyu`，目录应为 `D:\Tongyu\TongyuFramework`，不要套两层同名目录。没有 D 盘可用其他路径，后续命令相应修改。

```powershell
Set-Location D:\Tongyu\TongyuFramework -ErrorAction Stop
Test-Path .\install.bat
.\install.bat
```

`Test-Path` 应为 `True`。首次下载 PySide6 等依赖可能较大。脚本默认使用清华 PyPI 镜像，建立 `brain\.venv` 和 `desktop\.venv`（若存在兼容的旧解释器也可能复用）。独立新成员无需设置任何服务器凭据。安装会运行基础回归和联合测试，正常结尾包含：

```text
Full regression and integration: PASS
Tongyu Framework 0.5.0 READY.
```

安装脚本显示 0.5.0 是因为保留原基础版本号；主界面应显示 UI 0.5.1。Windows 缺少符号链接权限时，原符号链接测试可能出现 skip，不代表该项已经验证。

若默认镜像不可用，可在同一 PowerShell 中切换官方镜像后重试：

```powershell
$env:TONGYU_PIP_INDEX = 'https://pypi.org/simple'
.\install.bat
```

如果已有 `TongyuDesktop\.venv` 且版本不兼容，不要用旧解释器继续。创建 `desktop\.venv`、显式设置 `TONGYU_DESKTOP_PYTHON` 并安装桌面 requirements（见 1.2）。每个新窗口如需显式选择解释器，应重复设置变量。不要关闭 TLS/哈希校验来解决安装失败。

## 3. 本地开发运行（四人默认使用此方式）

本地开发服务是真实 Brain HTTP/SSE/WebSocket/SQLite 接口，模型使用确定性模拟，不需要 SSH、Qwen API Key，也不消耗 Token。各开发成员使用自己的本地开发数据库，不会影响正式服务器。

**PowerShell 窗口 A：启动本地 Brain。**

```powershell
cd D:\Tongyu\TongyuFramework
.\dev_server.bat
```

保持窗口运行，看到 `http://127.0.0.1:18761` 和 `No Qwen / SSH`。数据存放在 `brain/dev_data/accounts`。不要手动删除此目录，否则本地测试账号和数据可能丢失。

**PowerShell 窗口 B：启动本地客户端。**

```powershell
cd D:\Tongyu\TongyuFramework
curl.exe --noproxy "*" --connect-timeout 5 --max-time 10 http://127.0.0.1:18761/api/health
.\dev.bat
```

登录页提示本地联调、模拟模型。首次填写自己的用户名及密码，点击「注册新账号」，确认密码后自动登录；以后使用原账号登录。用户名 3–48 字符（英文字母、数字、点、下划线、连字符）；密码 12–128 字符。无需邀请码。开发账号由本地 Brain 创建，与正式 SCNet 的账号数据库不互通；不是另一套独立桌面账号。正式环境须单独注册自己的正式账号。

本地 Studio 地址：`http://127.0.0.1:18761/studio`。使用本地开发账号登录。

### 3.1 先做一次功能检查

1. 新建任务：输入普通问题，再追问；看到模拟回答及会话记录。
2. 专家·技能·连接器：浏览公共专家和专家团，使用「我的专家」创建、复制和修改一个私人专家；提交专家团任务并检查所选团队及步骤状态。
3. 定时任务：创建一次性 10 秒后任务；刷新列表并查询关联任务。`submitted` 表示已派发，不代表执行成功。
4. 资料库：新建/导入一份无敏感信息的 UTF-8 文本，查询关键字。
5. 助理 → 本地工具：选择一份无敏感信息的文本，确认单次授权读取。
6. 左下个人设置 → 记忆与数据：导出本人 JSONL；注册第二个账号确认个人会话、任务、专家及资料隔离。

纯 UI 演示另可使用 `demo.bat`，但它不提供真实注册或持久化，不能替代 `dev.bat` + `dev_server.bat`。本地模拟规划器不等于真正的大模型决策能力。

## 4. 远程连接现有 SCNet Brain（真实模型联调）

正式 Brain 已由负责人部署为 V0.5.0，使用 Qwen4-Max。服务器自身监听 `127.0.0.1:18760`；这个地址只能从服务器本机或经过转发访问。其他成员在自己电脑输入 127.0.0.1 不会自动连到 SCNet。

### 4.1 负责人当前可用的方式：已有 VS Code Remote SSH 端口转发

在你已授权的 VS Code Remote SSH 会话中，打开底部「端口 / PORTS」面板，将服务器 18760 转发到本机 127.0.0.1:18760，保持连接。若 VS Code 自动选择其他本地端口，需先改为 18760（本版 forwarded 模式固定该端口）。

Windows PowerShell：

```powershell
cd D:\Tongyu\TongyuFramework
Remove-Item Env:TONGYU_BRAIN_URL -ErrorAction SilentlyContinue
curl.exe --noproxy "*" --connect-timeout 5 --max-time 10 http://127.0.0.1:18760/api/health
.\start.bat
```

健康检查应显示 Brain 0.5.0、online、qwen4-max。负责人使用自己的既有 Tongyu 账号登录。每位其他成员若拥有独立、明确授权、可转发到**同一 Brain 实例**的 SSH 账号，也可使用相同的转发流程并注册自己的 Tongyu 账号。这种权限尚未为四人核实或开通；不要向成员分发 root/管理员 SSH 密码或 `owner` 密码，也不要关闭主机密钥验证。`start.bat --admin-ssh` 仅供已授权管理者联调。

### 4.2 团队推荐方式：统一 HTTPS/WSS 入口（完整 API 待验收）

成员只需一个 Tongyu 账号密码，无须 SSH。统一入口已指定为 `https://c-2128747457310965762.zzai.scnet.cn:58043`，已知映射为 `58043 → 容器 18762 → Brain 127.0.0.1:18760`。2026-12-08 早前外部检查 `/api/auth/me` 为 404；本会话后续复核已变为 `/api/health` 200、未认证 `/api/auth/me` 401、空 JSON 登录请求 422。健康信息报告 `qwen4-max`，尚需真实调用和完整 API、SSE、WSS 验收；代理的持久运行方式仍须指定操作者确认。不得将明文 HTTP 18760 直接暴露公网。独立配置、持久运行模板与操作步骤见 [HTTPS 接入交付](deploy/https/README.md)，开发结果与接口说明见 [B 交付记录](docs/B_ACCOUNT_DATA_HTTPS_HANDOFF.md)。

成员的 Windows PowerShell：

```powershell
cd D:\Tongyu\TongyuFramework
$env:TONGYU_BRAIN_URL = 'https://c-2128747457310965762.zzai.scnet.cn:58043'
curl.exe --noproxy "*" --connect-timeout 5 --max-time 10 "$env:TONGYU_BRAIN_URL/api/health"
curl.exe --noproxy "*" --connect-timeout 5 --max-time 10 -i "$env:TONGYU_BRAIN_URL/api/auth/me"
.\start.bat
```

地址不带 `/api/health`、账号密码、令牌、查询参数或额外路径。确认健康检查版本正确、未登录 `/api/auth/me` 为 401 且负责人已完成全链路验收后启动客户端，登录页显示「已配置 HTTPS 服务」。首次注册自己的正式 Tongyu 账号，之后登录即可。该环境变量只作用于当前窗口及其子进程，新 PowerShell 需要重新设置。客户端 HTTPX 不使用系统环境代理（`trust_env=False`），需保证该 HTTPS 地址能在成员电脑直接访问，TLS 校验正常。若网络必须经过组织代理，则由 B 完善兼容性，不使用 `-k` 或关闭证书校验。

没有授权的 SSH 转发或 HTTPS 服务入口之前，其他三位/四位成员仍可正常本地开发，但不能直接使用真实 SCNet Brain。真正的远程团队接入属于 B 与负责人的 P0 联调任务，不能用共享管理员凭据绕过。

### 4.3 负责人：服务器重启后的恢复命令

仅负责人在 SCNet Linux 终端执行。已有服务在线时不要再次启动。

```bash
cd ~/Harness_Agent/TongyuFramework/brain
source ../../.venv/bin/activate
export TONGYU_ACCOUNTS_DIR="$PWD/data/accounts"
python manage.py status
```

若确认为 STOPPED，且 18760 未被其他服务占用，执行：

```bash
python manage.py start --env ../../.env
python manage.py status
curl --noproxy '*' --connect-timeout 5 --max-time 10 http://127.0.0.1:18760/api/health
```

之前已在服务器 `.env` 中设置 `QWEN_TRUST_ENV=true`；启动服务时还需确保经过授权的 `http_proxy`、`https_proxy` 环境变量已加载。不要打印代理密码或 API Key。真实模型诊断（会消耗 Token）：

```bash
python -m diagnostics.live_smoke --username owner --multi-agent
```

使用原账号密码。若 502，查看 `tail -n 40 run/brain.log`，检查 Qwen 连接及代理。不要因此重新迁移数据库。当前已迁移成功，无需再次执行旧版备份迁移命令。服务器后台服务启动后终端可以关闭，但 SCNet 实例及联调所需的 SSH 转发须保持运行。

## 5. 修改代码后如何查看效果

VS Code 用「文件 → 打开文件夹」打开整个 `D:\Tongyu\TongyuFramework`，而不是另建一个 TongyuFramework 子目录。Python: Select Interpreter 根据正在编辑的模块选择 `desktop\.venv\Scripts\python.exe` 或 `brain\.venv\Scripts\python.exe`。两者是不同的依赖环境。启动脚本会选择相应解释器，通常不用手动激活。使用 `Ctrl+S` 保存源码。

| 修改内容 | 操作 | 效果在哪里看 |
|---|---|---|
| A：`app.py` / `ui/` | 退出客户端，窗口 B 重新执行 `dev.bat`；Brain 不用重启 | 新客户端的页面、Markdown、交互 |
| B：`client.py`、`connection.py`、`settings.py` | 重启客户端 | 注册、登录、连接、设置 |
| B：`platform.py`、`accounts.py`、`gateway.py` | 重启窗口 A 的本地 Brain，再重新登录客户端 | 用户、资料、导出、账号隔离 |
| C：`executor.py` | 重启客户端 | 本地助理与工具执行 |
| C：`runtime.py`、`qwen_client.py`、`devices.py` | 重启本地 Brain；必要时重新连接客户端 | Harness、模型/工具调度、设备返回 |
| D：`employees.py`、`catalog.py`、`orchestrator.py` | 重启本地 Brain；刷新专家及任务页 | 专家、团队编排与调度 |
| D：`workflow.py` | 重启客户端 | 任务状态、查询、取消与恢复 |
| D：`studio.html` | 重启本地 Brain 后在本地 Studio 刷新 | 网页管理和执行拓扑 |

本版本没有自动热重载。重启 Brain 前确认本地任务已结束：在窗口 A 按 Ctrl+C，等待服务退出，再执行 `dev_server.bat`。随后窗口 B 重启 `dev.bat` 或重新登录。仅修改 UI 时不需重启 Brain。模拟环境能够验证真实代码逻辑及接口，但不能替代真实 Qwen 的工具选择、规划及推理验证。

**重要区别：** 本地 `brain/` 源码修改不会自动同步到服务器。运行 `start.bat` 时，客户端使用自己的最新本地代码，但是云端执行的是 SCNet 已部署的 Brain。不要期待改了本地 `runtime.py` 或 `employees.py` 后，正式服务器立即生效。B/C/D 先在各自本地联调，再由负责人在隔离测试环境集成、验证、批准后部署；不允许成员随意覆盖正在服务的正式服务器代码或数据库。

## 6. 四个人的文件所有权、任务及验收

只在自己的文件范围内开发；需要新增 API、数据库字段或协议时，先通知负责人。下表路径均相对于工程根目录，`ui/` 等新增目录是可选的，不是现有文件。

### 人员 A：产品界面与交互（分支 feature/ui）

主文件 `desktop/tongyu_desktop/app.py`，可新增 `desktop/tongyu_desktop/ui/`。

- 参考 WorkBuddy：紧凑侧栏；新建任务、助理、专家·技能·连接器、定时任务、资料库、发现；左下个人设置，不增独立数字员工/数据中心一级入口。
- 新建任务：输入、附件、工作区、权限选择、历史分组及搜索；对话支持实时 Markdown、公式、表格、代码、复制与产物预览。
- 专家中心：公共专家、专家团、我的专家卡片、分类、搜索、详情、创建/复制/编辑、指定团队；保持真实 team_id。
- 助理、定时任务、资料库、发现及设置：真实 API 交互；未实现微信、第三方服务等功能明确标记待接入。
- 异步网络和渲染：任务轮询不阻塞、不整页闪烁；切换任务不显示旧请求结果；展示真实执行状态和错误。

首轮验收：六项导航、实际专家创建与团队任务、Markdown 及任务状态正确，原生 Windows 界面正常。不能只交静态设计。

### 人员 B：账号与数据（分支 feature/platform）

主文件 `brain/tongyu_brain/platform.py`。独占配套：`brain/tongyu_brain/accounts.py`、`gateway.py`；`desktop/tongyu_desktop/client.py`、`connection.py`、`settings.py`。

- 统一账号：注册登录、密码管理、Token、设备、数据隔离、断线恢复、HTTPS/WSS 接入。与负责人解决团队远程连接，避免 SSH 管理密码共享。
- 数据轨迹：记录用户输入/输出、任务计划、员工及版本、工具行动与结果、模型 usage、异常、用户反馈，按 account_id/session_id/request_id/task_id/agent_id 等关联。
- 数据导出：本人 JSONL/JSON/CSV、筛选、脱敏、成功与失败/截断区分；模型明确开放且允许保存的推理字段与 C 协作。不能伪造不可获得的内部思维链。汇总研究数据需独立授权。
- 个人资料库：文件管理、文本与 Office/PDF 解析、检索/RAG、引用溯源；长期记忆及删除管理后续推进。

首轮验收：双账号不能互访；能够导出真实完整的结构化轨迹；连接安全，凭据不进入导出。HTTPS 尚未开通是明确的部署依赖。

### 人员 C：Agent Harness 与本地执行（分支 feature/runtime）

主文件 `brain/tongyu_brain/runtime.py`。独占配套：`brain/tongyu_brain/qwen_client.py`、`devices.py`；`desktop/tongyu_desktop/executor.py`。

- 共享执行循环：上下文构建、模型工具选择、参数 Schema 校验、权限、执行、反馈、重新规划、验证、取消和预算。所有专家使用同一 Harness，模型决策不以关键词硬编码替代；确定性安全控制不能取消。
- 本地工具：先实现授权文件读写、CSV/JSON、受控 Python；随后扩展 PowerShell、Office、浏览器和 Computer Use。拒绝越权，不提供不受限远程 Shell。
- Skills：注册、安装、解析 SKILL.md、调用及版本、安全检查。MCP：服务发现、真实调用、授权范围、连接测试及审计。
- 模型适配：正常及流式响应、模型实际开放的推理数据/工具调用，向 B 产生真实执行事件。

首轮验收：用户指令驱动模型调用真实工具，读取本地样例 CSV，生成可验证 Markdown 文件，失败能够返回反馈，越权被拦截。真实模型能力在获授权的测试 Brain 上验证。

### 人员 D：数字员工与多智能体（分支 feature/employees）

主文件 `brain/tongyu_brain/employees.py`。独占配套：`brain/tongyu_brain/catalog.py`、`orchestrator.py`、`studio.html`；`desktop/tongyu_desktop/workflow.py`。

- 公共数字员工、私人专家、公共/私人专家团配置：名称、角色、技能、工具、知识、权限、版本和发布。公共专家由管理员发布，各账号任务上下文隔离。
- 动态多智能体协作：任务分解、成员选择、DAG 校验、串并行、上下文传递、结果审核及汇总、取消/失败恢复。调用 C 的共享 Harness，不另写执行引擎。
- 用户明确指定全部员工时，验证计划覆盖要求。当前专家团允许按任务选成员子集，不能把单节点当成完整团队验收。
- Studio：真实任务拓扑、状态及结果；管理员创建/发布界面及 RBAC 待完善。定时调度：持久化、避免重复执行、时区及设备离线等待。员工评测、经验及进化作为后续扩展。

首轮验收：公共专家发布、私人专家隔离、至少三员工按依赖执行，真实步骤与结果可查；联调时使用 C 的执行引擎。

### 负责人

独占 `brain/tongyu_brain/main.py`、`db.py`、`config.py`、`dev_server.py`，桌面 `api.py`、`demo.py`、程序入口、安装脚本、依赖、公共测试及 README。四人可新增各自专属测试文件（如 `test_a_*.py`）；公共接口和数据迁移由负责人审核。禁止把 `.env`、真实数据库、个人导出、凭据、虚拟环境、日志或备份提交到 Git。原 `.gitignore` 已排除多种运行数据，仍需手工审查新增文件及 `.bak_*`。

## 7. 代码测试与交付

每次修改完成后，先在本地开发环境验证相应功能。然后关闭开发服务或确保不与测试资源冲突，执行：

```powershell
cd D:\Tongyu\TongyuFramework
.\verify.bat
```

该脚本执行 Brain 23 项、Desktop 20 项原始测试、Qt 导入检查和综合接口测试；新增测试数会随开发增加。另运行此次补丁附带的 UI 逻辑测试及可选 Qt 构造测试：

```powershell
$py = "$PWD\desktop\.venv\Scripts\python.exe"
# If the project reuses another interpreter, set $py to that actual path.
& $py .\test_ui_logic.py
& $py .\check_ui.py "$PWD"
```

`test_ui_logic.py` 是原补丁的 7 项无 Qt 方法逻辑测试；`check_ui.py` 是 Windows 本地 Qt 构造、卡片、团队选择、Markdown 检查，不连接 Brain，不调用 Qwen。两者是当前 UI 基线检查；UI 重构后由 A 和负责人相应更新测试，不能为了通过而删除必要断言。真实 GUI 闪烁及显示还需人工验证。

Git 推荐由负责人创建私有仓库、提交干净基线，再分发仓库访问权限（没有仓库时先发 ZIP）。成员 clone 后创建自己的分支；例如 A：

```powershell
git switch -c feature/ui
# Edit, save, and test your files.
git status
git diff
```

只提交本人拥有的文件及测试，先审查 diff，不使用 `git add .` 盲目提交本地数据。提交后由负责人审核并合并，公共文件修改先沟通。四位成员交付：源码或 Git 分支、修改文件清单、简短说明、运行截图/测试输出、已知未完成事项。

建议首轮 10 个工作日：第 1–2 天安装及冻结接口，第 3–6 天独立开发，第 7–8 天模块测试，第 9–10 天合并和联合验收。最终任务：新用户调用科研专家团，读取授权工作区 CSV、分析并保存报告、展示实际执行过程、导出自己的 JSONL 轨迹。

## 8. 公共接口约定（当前基线）

| API | 方法 | 作用 |
|---|---|---|
| `/api/auth/register`、`/api/auth/login` | POST | 直接注册、认证 |
| `/api/auth/me`、`/api/auth/logout` | GET、POST | 当前身份、注销 |
| `/api/sessions` | GET/POST | 会话 |
| `/api/chat`、`/api/chat/stream` | POST | 普通对话、SSE |
| `/api/agents`、`/api/agents/{agent_id}` | GET、PUT | 公共及私人专家、私人专家修改 |
| `/api/workbench/capabilities` | GET | 专家、团队、技能、连接器 |
| `/api/workbench/jobs` | POST | instruction、employee_id 或 team_id（二选一）、skill_id、library_query |
| `/api/tasks/{task_id}` | GET | 计划、步骤、状态、结果 |
| `/api/workbench/schedules` | GET/POST | 一次性延时调度 |
| `/api/workbench/library` | GET/POST | 个人文本资料与搜索 |
| `/api/workbench/export` | GET | 本人 JSONL |
| `/api/devices`、`/ws/users/{account_id}/devices/{device_id}` | HTTP、WS | 受限本地工具设备通道 |

桌面通过 `api.py` 统一调用。服务端从认证会话确定 account_id，客户端不能指定任意其他用户。SSE 事件保留 start/delta/usage/done/error。导出 record_type 包含 interaction_input、interaction_output、interaction_turn、task、employee_step、trace；用关联 ID 还原记录，不能把同一轮重复计算为多个训练样本。公共专家目录版本及实际员工步骤须可追溯。

## 9. 常见问题与窗口管理

| 现象 | 优先检查 |
|---|---|
| `dev.bat` 无法连接 | 本地 Brain 窗口是否在线；18761 健康检查；不要误用 start.bat |
| `start.bat` 无法连接 | 18760 转发是否有效，或 HTTPS 环境变量及真实网络入口是否配置 |
| 401 Unauthorized | 当前环境是否已注册该账号，密码是否正确；开发和正式数据库独立 |
| 502 Bad Gateway | 负责人查看 Brain 日志和 Qwen 网络/代理，不重复迁移数据库 |
| 修改代码不生效 | 保存文件、检查打开的工程路径；按第 5 节重启对应服务 |
| 界面闪烁或卡片异常 | 确认 UI 0.5.1，保存截图与复现步骤交 A |
| 关闭旧工程后无法启动 | 检查是否依赖旧 .venv，按第 1.2 节建立独立解释器 |

本地开发时保留窗口 A（dev_server），窗口 B 运行客户端；VS Code Remote SSH 可关闭。远程联调时保留 SCNet Brain 和授权端口转发或已配置的 HTTPS 服务；无需启动本地模拟 Brain。退出客户端不等于停止云端服务。服务重启前先确认任务结束。

## 10. 此分发包的测试结果与边界

本次在 Linux/Python 3.13 测试环境重新合并并执行：源码编译检查通过；Brain 23 项、Desktop 20 项、UI 逻辑 7 项测试全通过，1 项真实回环 HTTP/SSE/WebSocket 综合测试通过。测试模型为模拟模型。没有 Windows/PySide6 实机环境，未重新运行 Windows BAT 和原生 Qt 检查；现有 SCNet 已通过用户此前的真实 Qwen 对话及双员工文本任务验收，但本次没有重新远程部署或运行真实模型。

当前是开发基线，不是成熟生产系统。已有：直接注册、独立用户空间、公共专家/专家团、私人专家、基础共享 Harness、多员工文本任务、一次性调度、文本资料库、个人 JSONL 及受限本地文本读取。完整自主工具循环、Office、Computer Use、真实第三方 MCP、长期记忆、员工自进化、完整团队空间和管理员发布 UI 均需后续开发。HTTPS 团队入口未验证/部署，不能声称四人已能直接远程连接。模型未开放的内部思维链不可获得。
