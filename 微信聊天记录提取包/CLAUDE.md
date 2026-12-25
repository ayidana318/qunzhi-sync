# Claude Code 自动执行入口

请立即阅读并严格遵循同目录下的 `AGENTS.md`（以及 `wechat-chat-exporter/SKILL.md`）。

核心原则：
1. 不要让用户手动敲任何命令行，所有环境安装、微信数据库探测与聊天记录导出均由你自动执行；
2. 首次运行先执行 `python3 wechat-chat-exporter/scripts/install_skill.py`（Windows 用 `py -3` 或 `python`），之后统一使用输出的 `RUNTIME_PYTHON`；
3. 严禁在对话中打印 `~/.wechat-chat-exporter/capture/captured_keys.json` 内的密钥明文，严禁修改微信原数据库文件。
