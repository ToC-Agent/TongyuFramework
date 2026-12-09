# B：SCNet HTTPS 接入交付

目标入口为 `https://c-2128747457310965762.zzai.scnet.cn:58043`，沿用
`58043 → 容器 18762 → 127.0.0.1:18760`。本目录只提供独立配置，不修改系统其他站点。

2026-12-08 从开发机进行 TLS 校验开启、无凭据的外部检查：早前 health 为 200、auth/me
为 404；本会话后续复核已为 health 200、auth/me 401、空 JSON 登录请求 422。基础检查
通过，完整 API、真实模型、SSE/WSS 和代理持久运行方式仍须验收。后续切换前先由指定
操作者检查当前 18762 的实际进程；不能根据旧的 404 记录直接停止现有服务。

## 指定操作者部署

1. 确认 SCNet TLS 证书、映射和容器入口访问策略；18760 仍只监听 loopback。
   确认 Nginx 实际路径、systemd 是否可用、18762 临时进程的归属与恢复方式。
   配置中的 18762 是 SCNet 容器内部 HTTP 接入端口，不另开公网明文入口。
2. 沟通窗口并备份应用和接入配置，确认没有其他成员任务运行。按主手册运行 Brain
   回归；迁移只在 Brain 正常启动时执行，禁止手工改在线数据库。发布代码后由指定
   操作者按原 manage.py 流程重启，B 不代读 `.env`。
3. 为本实例创建无登录权限的 `tongyu-proxy` 服务账号。将本目录 nginx.conf 安装到
   `/etc/tongyu-proxy/nginx.conf`，配置属主管理员且代理账号只读；状态目录
   `/var/lib/tongyu-proxy` 及 logs、client_body、proxy_temp 子目录属代理账号、0700。
   安装 service 文件到 `/etc/systemd/system/tongyu-proxy.service`，logrotate 文件到
   `/etc/logrotate.d/tongyu-proxy`（目标环境需有 logrotate 定时任务）。
4. **在目标环境**执行完整配置检查，不能以开发机检查替代：

   ```bash
   sudo -u tongyu-proxy /usr/sbin/nginx -t -p /var/lib/tongyu-proxy/ -c /etc/tongyu-proxy/nginx.conf
   ```

5. 本机确认 `127.0.0.1:18760/api/health` 为 200、`/api/auth/me` 为 401；确认注册、
   登录限流及团队使用策略后，指定操作者仅停止已识别的 18762 临时服务，保留恢复命令。
   不使用通配进程名 kill。再执行 `systemctl daemon-reload`、
   `systemctl enable --now tongyu-proxy` 并检查状态。若容器无 systemd，需负责人提供
   已批准的进程监督器，再使用相同 `nginx -t` 和前台启动命令；不要依赖终端后台任务。
6. 检查外部 HTTP/SSE/WSS 全链路。失败时停止本实例，由操作者恢复已备份的临时服务；
   不回退账号数据库或其他站点。Nginx 配置成功不代表 SCNet 支持流式/WSS。

## 限制与日志

普通用户权限由 Brain 的服务端身份决定，注册为 `owner`/`admin` 不提升权限。
注册/登录共用原每分钟全局 40 次、每用户名 6 次限制，密码派生并发 2。
网关每账号最多 8 个同时 HTTP 请求、4 个设备连接，全局分别为 64、32；模型并发 3，
在途与等待合计 24，等槽位最多 30 秒。超过容量明确失败，不重放请求。
每个账号最多保留 20 个登录会话。当前每进程最多 128 个常驻账号 runtime；达到上限
返回 503，扩容需规划 runtime 回收。所有限制为单 Brain 进程；多 worker 部署前需集中式
限流和任务协调，不能直接增加 worker 数。

基础 Nginx 配置兼容 nginx-light（开发机编译时禁用了 limit_conn/limit_req），使用单
worker 的 256 连接上限和请求头/请求体超时；每账号限流在 Brain 实施。若目标装有完整
模块，负责人可另加网关限流，但不能把 SCNet 转发 IP 误当成各用户身份。

普通请求体最大 256 KiB；资料上传最大 8 MiB，读请求体最长 15 秒；模型、资料和导出
仍须按实际磁盘容量监控。代理只记录时间、方法、路由类别、状态、字节数和耗时，不记录
URL、查询参数、Authorization、请求体、账号/设备标识或 IP。原生 Nginx 错误日志可能
携带 URL，本实例关闭请求错误日志；启动和配置诊断保留在服务日志。随附 access.log
轮转配置，最多保留七份；Brain 的 Uvicorn 访问和 WebSocket 握手日志也会遮蔽资源路径
和查询参数。不要为排障开启带请求内容的 debug 日志。

配置依据：[Nginx 代理模块](https://nginx.org/en/docs/http/ngx_http_proxy_module.html)、
[WebSocket 升级](https://nginx.org/en/docs/http/websocket.html)、
[连接限制](https://nginx.org/en/docs/http/ngx_http_limit_conn_module.html)。

## Windows 验收

```powershell
$u = 'https://c-2128747457310965762.zzai.scnet.cn:58043'
curl.exe --noproxy '*' --max-time 15 -i "$u/api/health"
curl.exe --noproxy '*' --max-time 15 -i "$u/api/auth/me"
$env:TONGYU_BRAIN_URL = $u
.\start.bat
```

按以下顺序填写实际结果，不用开发机测试替代四人的远程验收：

| 检查 | 通过标准 | 当前状态 |
|---|---|---|
| 无账号检查 | health 200，auth/me 401 | 后续复核通过；登录空请求 422 |
| 两个测试账号 | Desktop 注册/登录/退出；旧 Token 401 | 用户 Mac 正式服务双账号注册/登录与切换成功；旧 Token 401 待复核 |
| 流式对话 | 第一段在生成结束前可见；完成标志、失败及截断可区分 | 用户反馈对话成功；首段时序、失败及截断未单独记录 |
| 专家团 | 公共员工可用，普通账号无法发布公共配置 | 用户反馈正式任务 succeeded；发布权限待目标复核 |
| 个人导出 | JSONL/JSON/CSV、时间/任务筛选、凭据脱敏 | 用户反馈正式 JSONL 导出成功且找到任务/步骤/轨迹；其他格式、筛选及脱敏待目标复核 |
| 本地读取 | WSS 握手及设备令牌验证；用户授权一次读取 | 用户 Mac 单次授权文件往返成功；无效设备令牌拒绝待目标复核 |
| 账号隔离 | B 访问 A 的会话、任务、资料、设备、导出被拒 | 用户反馈第二个正式账号直接查询第一个账号任务被拒；其他资源与导出拒绝待目标验证 |
| 四人使用 | 四个独立账号同时使用，容量限制生效 | 待目标验证 |

部署批准与主文件接线批准是两件事。提供本目录不表示已重启 SCNet 或替换 18762。
