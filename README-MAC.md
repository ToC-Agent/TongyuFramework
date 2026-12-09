# Mac 客户端与远程 Linux Brain

Mac 运行桌面客户端并选择本机文件；Linux 运行 Brain。VS Code Remote SSH 的集成终端
运行在 Linux 上。以下安装和启动命令均在 Mac 自带“终端”应用执行。

源码仓库不提交生成的 ZIP。维护者可在任意已有 Python 的开发机仓库根目录执行
`python -B desktop/package_mac.py`，生成 `artifacts/TongyuDesktop-mac.zip` 和 SHA256 文件，
再按下面的步骤传给 Mac。已经在 Mac 克隆源码的用户可直接在仓库根目录运行两个脚本。

## 下载和安装

下载 `artifacts/TongyuDesktop-mac.zip` 到 Mac 的 Downloads（下载）文件夹并解压，得到
`TongyuDesktop-mac` 文件夹。包内只含桌面客户端源码、依赖声明、启动脚本和本说明。

也可在 Mac 终端执行下面的传输命令；先把 `你的SSH别名` 替换为连接当前 Linux 开发机的
VS Code SSH 别名（沿用已有 SSH 配置和主机密钥校验）：

```bash
scp '你的SSH别名:/data1/arlab/TongyuFramework/artifacts/TongyuDesktop-mac.zip' ~/Downloads/
```

需要 Python 3.11 或更新版本。若尚未安装，可从
[Python 官方 macOS 下载页](https://www.python.org/downloads/macos/)选择 Python 3.13 的
macOS 安装包；安装后重新打开终端。

首次安装：

```bash
cd ~/Downloads/TongyuDesktop-mac
bash install-mac.sh
bash start-mac.sh
```

安装器仅在 `desktop/.venv` 安装客户端依赖。可用
`TONGYU_MAC_PYTHON=python3.13 bash install-mac.sh` 指定解释器。macOS 和 Python 版本需要
满足 pip 所选择的 PySide6 发行版要求；依赖安装失败时保留终端错误，不能当作安装成功。

以后启动只需 `bash start-mac.sh`。源码目录可以放在其他位置，先 cd 到实际目录即可。

## 连接正式服务

启动脚本默认配置以下 HTTPS origin：

```text
https://c-2128747457310965762.zzai.scnet.cn:58043
```

登录页应显示“已配置 HTTPS 服务”。首次注册自己的正式账号，密码至少 12 字符。
18761 模拟环境的账号和数据不会自动同步到正式服务。

需要切换入口时，在同一 Mac 终端先设置 `TONGYU_BRAIN_URL`，再运行启动脚本。
正式 HTTPS 模式不依赖 VS Code 端口转发。TLS 校验保持开启。

“记住登录令牌”在 Mac 上使用系统钥匙串；凭据库拒绝访问或不可用时会提示失败，不回退到
明文保存。实现显式选用 [keyring 的 macOS Keychain 后端](https://keyring.readthedocs.io/en/latest/#config-file-content)。
系统可能弹出钥匙串访问提示，请根据当前 Python 客户端操作判断是否允许。

## 验收顺序

1. 登录后在对话中发送短问题，检查真实回答和逐段输出；完成标志正常。
2. 在团队协作中运行任务，确认 `succeeded`、结果和真实轨迹。
3. 在 Mac 的 Downloads 目录创建一份 UTF-8 文本文件，只写入测试内容。
   在“助理 → 本地工具 → 选择文本文件并联调”选择它并确认单次授权，检查返回内容与
   “真实 HTTP / WebSocket / 本地文件往返成功”提示。这是在验收 Mac 到 Brain 的 WSS。
4. 个人设置中导出自己的记录，用两个正式账号重复跨账号读取/导出拒绝与脱敏测试。
5. 如需自动登录，勾选记住登录令牌，退出应用后重开检查自动登录，再退出账号检查注销。

这次补充在 Linux 上验证了客户端自动测试和脚本语法；Mac 图形界面、真实钥匙串、
SSE/WSS 端到端连接仍需在 Mac 上实际验收。

## 继续测试模拟服务

保持已有 VS Code 的 18761 端口转发，在 Mac 终端运行：

```bash
bash start-mac.sh --dev
```

此模式使用 Mac 的 `127.0.0.1:18761`，连接已转发的 Linux 模拟 Brain。
