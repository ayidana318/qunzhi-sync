---
name: wechat-chat-exporter
description: "全平台（Windows + macOS）电脑微信 4.x 本地聊天记录只读提取技能。当用户提到导出微信群聊记录、提取群内某位老师/群友（如林子哥/树林）发言、汇总群精华做网页/复盘，或打开本工具包时立即触发。全程由 Agent 自动运行脚本，用户零命令行操作。"
---

# WeChat Chat Exporter（Win & Mac 微信 4.x 聊天记录只读提取技能）

本技能支持 **Windows** 与 **macOS** 上的微信 4.x（`xwechat_files/*/db_storage`），能够实时合并 SQLite `-wal` 最新消息、自动解析群内专属昵称，将指定微信群导出为 **Markdown + Excel CSV + 离线可搜索 HTML 网页报告**，并支持按发言人（`--sender`）精准提取干货。

## 铁律与安全边界

1. **用户零敲命令**：全程由你运行脚本，用简短大白话向用户汇报或提示配合动作。
2. **只读不碰原库**：底层全部采用临时只读副本（`mode=ro&immutable=1`）并在读取后立即清理临时文件，绝不改动微信原库，绝不代发或修改任何微信消息。
3. **密钥隔离与保密**：运行环境与本机密钥统一存放在 `~/.wechat-chat-exporter/`，**严禁在对话或任何文档中输出 `captured_keys.json` 的密钥十六进制内容**。

---

## 执行步骤

设 `<SKILL_DIR>` 为本 `SKILL.md` 所在目录。

### 1. 确保隔离运行环境就绪

先检查默认隔离 Python 是否已存在：
- Windows: `~/.wechat-chat-exporter/runtime/.venv/Scripts/python.exe`
- macOS: `~/.wechat-chat-exporter/runtime/.venv/bin/python3`

若不存在，先运行一次安装脚本（自动建环境并注册全局技能）：
```bash
python3 "<SKILL_DIR>/scripts/install_skill.py"
```
*(Windows 若无 `python3` 则用 `py -3` 或 `python`)*
拿到输出的 `RUNTIME_PYTHON` 作为 `<PY>`。

### 2. 探测数据库与校验密钥

```bash
"<PY>" "<SKILL_DIR>/scripts/export_wechat.py" discover
```

- 若 `DEFAULT_SECRET_EXISTS=True`，立即验证：
  ```bash
  "<PY>" "<SKILL_DIR>/scripts/export_wechat.py" verify
  ```
  验证返回码为 `0`（`contact.db` 与 `message_*.db` 均为 `OK=`）时，**直接跳到第 4 步导出**，无需用户重抓密钥。
- 若尚未抓密钥或验证失败，按第 3 步分平台引导一次。

### 3. 首次获取本机密钥（仅首次执行）

- **Windows (`PLATFORM=win32`)**：
  1. 先运行 `"<PY>" "<SKILL_DIR>/scripts/win_capture_key.py" --prepare-wx-key`（自动下载并做 SHA-256 校验 `wx_key 2.0.0`）。
  2. 请用户把电脑微信**退出登录**停在登录按钮界面（先别点登录），回复「好了」。
  3. 用户回「好了」后，运行 `"<PY>" "<SKILL_DIR>/scripts/win_capture_key.py" --launch-elevated`，提示用户在弹出的 Windows 授权框点「是」，然后点击登录微信并保持打开 15 秒。
  4. 看到 `KEY_CAPTURED` 后执行 `verify` 确认成功。

- **macOS (`PLATFORM=darwin`)**：
  1. **必须使用系统自带 `/usr/bin/python3`** 运行 `mac_capture_key.py`（依赖系统 `lldb` 绑定）：
     ```bash
     /usr/bin/python3 "<SKILL_DIR>/scripts/mac_capture_key.py"
     ```
  2. 提示用户切到 Mac 微信：点开目标群上下滑两下历史消息，再点一下左侧「通讯录」。
  3. 若输出 `SIP_OR_ATTACH_BLOCKED=`，立即停止重试，用大白话说明原因：macOS 默认开启 SIP 拦截了调试器附加，用户可自行决定是否在恢复模式临时 `csrutil disable` 抓一次密钥（抓完即可 `csrutil enable` 恢复，后续导出不再需要关 SIP），或在已同步消息的 Windows 电脑上免重启提取。

### 4. 搜索群聊、核对并导出

```bash
# 1) 按关键词找群
"<PY>" "<SKILL_DIR>/scripts/export_wechat.py" list-groups --query "<关键词>"

# 2) 预检消息量与起止时间（支持 --days N 或 --since YYYY-MM-DD --until YYYY-MM-DD）
"<PY>" "<SKILL_DIR>/scripts/export_wechat.py" audit --target "<完整群名或@chatroom>" --days 7

# 3) 正式导出（可选 --sender "树林" 只提指定人发言）
"<PY>" "<SKILL_DIR>/scripts/export_wechat.py" export --target "<完整群名或@chatroom>" --days 7 --output-dir "./微信导出结果"
```

导出后主动告知用户 `.md`、`.csv`、`.html` 所在目录，并询问是否需要直接基于导出的聊天干货生成网页、复盘或知识库。排障细节见 `references/troubleshooting.md`。
