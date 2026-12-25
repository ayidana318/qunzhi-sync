# 微信聊天记录提取包｜全 Agent 自动执行指南

当用户打开本文件夹，或把本文件夹丢给你（Codex / Claude Code / Antigravity / Cursor / Windsurf / Trae / OpenCode / WorkBuddy 等任意 AI Agent）时，**请全程自动替用户运行下方命令，不要让用户自己敲任何终端命令**。你只需要用大白话告诉用户当前进度，以及唯一一次需要用户点一下微信的简单动作。

---

## 核心安全底线（必须遵守）

1. **只读不改**：严禁修改、移动或写入微信原始 `db_storage` 目录；严禁代发、撤回或删除任何微信消息。
2. **密钥零泄露**：本机密钥统一保存在用户主目录 `~/.wechat-chat-exporter/capture/captured_keys.json`（文件夹外部，防止误打包分享）。**严禁读取并在对话中打印密钥明文**。
3. **跨平台自适应**：本包同时支持 **Windows（64 位微信 4.x）** 与 **macOS（Mac 微信 4.x）**，请先通过脚本自动识别系统，不要猜路径。

---

## 标准自动执行流程（共 4 步）

### 第 1 步：一键建环境 + 注册全局技能（全自动）

在当前目录执行（Windows 优先用 `py -3` 或 `python`，macOS 用 `python3`；Windows 需 64 位 Python 3.10～3.14）：

```bash
python3 wechat-chat-exporter/scripts/install_skill.py
```
*(Windows 若无 `python3` 命令则运行 `py -3 wechat-chat-exporter/scripts/install_skill.py` 或 `python wechat-chat-exporter/scripts/install_skill.py`)*

- 脚本会在 `~/.wechat-chat-exporter/runtime/.venv` 自动建好隔离环境（自动避开 Mac Homebrew PEP 668 报错），安装 `pycryptodome`、`zstandard`（Windows 额外装 `psutil`），并把技能同步到 `~/.agents/skills`、`~/.claude/skills`、`~/.codex/skills`。
- **记下输出最后一行的 `RUNTIME_PYTHON=...` 路径**，后续所有 `export_wechat.py` 与 `win_capture_key.py` 命令一律使用这个 `RUNTIME_PYTHON` 执行！

---

### 第 2 步：自动探测微信数据库与已有密钥（全自动）

使用第 1 步得到的 `<RUNTIME_PYTHON>` 运行：

```bash
"<RUNTIME_PYTHON>" wechat-chat-exporter/scripts/export_wechat.py discover
```

- 如果输出 `DEFAULT_SECRET_EXISTS=True`：立刻运行验证：
  ```bash
  "<RUNTIME_PYTHON>" wechat-chat-exporter/scripts/export_wechat.py verify
  ```
  只要 `contact.db` 和 `message_*.db` 显示 `OK=`（退出码为 `0`），**说明本机之前已经抓过密钥且依然有效，直接跳到第 4 步导聊天记录，千万不要折腾用户重登微信！**
- 如果输出 `DEFAULT_SECRET_EXISTS=False` 或 `verify` 失败，进入第 3 步引导用户抓一次本机密钥（抓完一次永久保存在本机，以后再导任何群都不用重抓）。

---

### 第 3 步：首次抓本机密钥（仅首次需要用户配合 10～15 秒）

#### 情况 A：`PLATFORM=win32`（Windows 电脑）

1. 你先在后台预装并做 SHA-256 校验官方 `wx_key 2.0.0`：
   ```bash
   "<RUNTIME_PYTHON>" wechat-chat-exporter/scripts/win_capture_key.py --prepare-wx-key
   ```
2. 校验通过后，用大白话发一条简短消息请用户做一个动作：
   > 「环境已经帮你装好啦！第一次读取电脑微信需要拿一下本机数据库钥匙（全程只存在你电脑本地，以后再导不用重复做）：
   > 1. 请先把电脑微信**退出登录**，停在有『进入微信 / 登录』按钮的界面（**先别点登录**）；
   > 2. 停好后回我一句『**好了**』，我给你弹系统授权框。」
3. 等用户回复「好了」后，运行提权监听命令：
   ```bash
   "<RUNTIME_PYTHON>" wechat-chat-exporter/scripts/win_capture_key.py --launch-elevated
   ```
   同时提示用户：**「请在刚弹出的 Windows 授权框点『是』，然后正常点微信登录（手机确认一下），登录进去后保持微信打开等 15 秒就行！」**
4. 看到 `KEY_CAPTURED` 后，自动跑一遍 `verify` 确认 `OK=`，即可进入第 4 步。

#### 情况 B：`PLATFORM=darwin`（Mac 电脑）

1. **注意：Mac 抓密钥必须固定用系统自带的 `/usr/bin/python3`**（只有它自带 Apple `lldb` 模块）。
2. 先告诉用户接下来要做的两个小动作，同时启动抓密钥脚本（或后台启动后立刻提示用户）：
   ```bash
   /usr/bin/python3 wechat-chat-exporter/scripts/mac_capture_key.py
   ```
   用大白话提示用户：
   > 「请现在切到 Mac 微信做两个小动作（约 10 秒）：
   > 1. 点开你想导出的那个微信群，上下滑动两下历史消息；
   > 2. 再点一下微信左侧的『通讯录』图标。」
3. **如果输出包含 `SIP_OR_ATTACH_BLOCKED=`**：
   - 不要反复重试！这是因为 macOS 默认开启了 SIP（系统完整性保护），禁止 `lldb` 附加到微信进程。
   - 请用 3 句大白话客观告诉用户可选方案，由用户自己决定：
     1. **Mac 原生方案**：如果愿意临时关一次 SIP 抓密钥，可关机后长按电源键进「恢复模式 → 顶部实用工具 → 终端」输入 `csrutil disable` 重启；抓完密钥存好后，随时可同样方式输入 `csrutil enable` 重新打开保护（密钥存好后，平时导出不再需要关 SIP）。
     2. **Windows 免重启平替**：如果手头有 Windows 电脑，登录微信勾选「同步最近消息」后在 Windows 上用本包，无需重启即可直接提取。

---

### 第 4 步：查群、核对条数并导出（支持按人筛选，直连做网页！）

1. 如果用户还没说导哪个群，用一句话问他：「**你想导出哪个微信群？要导最近几天的，还是要顺便只筛选某个人（比如林子哥/树林）的发言？**」
2. 先搜索或预检群聊（避免同名群导错）：
   ```bash
   # 模糊搜群名
   "<RUNTIME_PYTHON>" wechat-chat-exporter/scripts/export_wechat.py list-groups --query "<群名关键词>"

   # 预检精确条数与时间范围（可选 --days 7 或 --since 2026-12-04 --until 2026-12-14）
   "<RUNTIME_PYTHON>" wechat-chat-exporter/scripts/export_wechat.py audit --target "<完整群名或@chatroom>" --days 7
   ```
3. 执行导出（默认输出到当前工作目录下的 `./微信导出结果/`）：
   ```bash
   # 导出全群消息（生成 .md + .csv + 可搜索离线网页 .html + manifest.json）
   "<RUNTIME_PYTHON>" wechat-chat-exporter/scripts/export_wechat.py export --target "<完整群名或@chatroom>" --days 7 --output-dir "./微信导出结果"

   # 若用户只想提取某位老师/群友的干货（例如提取 树林 的发言用来做第一个网站）：
   "<RUNTIME_PYTHON>" wechat-chat-exporter/scripts/export_wechat.py export --target "<完整群名或@chatroom>" --days 14 --sender "树林" --output-dir "./微信导出结果"
   ```
4. 导出完成后，把生成的文件夹路径（包含便于发给 AI 读的 `.md`、Excel 可打开的 `.csv`、以及浏览器可直接搜索阅读的 `.html`）用大白话发给用户，并主动问一句：
   > 「聊天记录已经帮你导好啦！要不要我现在直接读这份记录，帮你提炼干货或者直接做成一个好看的网页？」
