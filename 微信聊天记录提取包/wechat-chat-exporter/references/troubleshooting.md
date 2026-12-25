# 常见问题与排障速查（Windows & macOS）

## 1. `NO_DB_ROOT_FOUND`（找不到微信数据库目录）
- **原因**：电脑上还没登录过微信 4.x，或者微信把文件保存到了自定义目录。
- **处理**：打开电脑微信 → 左下角设置 →「账号与存储 / 文件管理」查看存储位置，在命令中加上 `--db-root "<你的 xwechat_files/微信号/db_storage 路径>"` 即可。

## 2. Windows 提示 `PYTHON_X64_310_314_REQUIRED` 或找不到 Python
- **原因**：`wx_key 2.0.0` 官方预编译包支持 64 位 Windows Python `3.10`～`3.14`（不支持 32 位 Python 或微软商店未安装的空占位 `python.exe`）。
- **处理**：安装官方 64 位 Python 3.12（勾选 `Add python.exe to PATH`），再重新运行 `install_skill.py`。

## 3. Windows 抓密钥超时（`TIMEOUT`）
- **原因**：抓密钥监听必须在微信**点击登录的那一刻**已经在后台处于 `LISTENING` 状态；如果微信本来就已经登录着，内存初始化已完成，就不会触发登录密钥回调。
- **处理**：先把电脑微信退出到登录界面（先别点进入），等脚本输出 `UAC_PROMPTED` 并在系统弹窗点「是」之后，再点微信登录。

## 4. macOS 提示 `SIP_OR_ATTACH_BLOCKED`
- **原因**：macOS 系统完整性保护（SIP）默认阻止 `lldb` 调试器附加到 App Store / 官方签名的微信进程。
- **处理**（由用户自行决定）：
  1. 关机后长按开机键（Apple 芯片）进「选项 → 顶部菜单实用工具 → 终端」，执行 `csrutil disable` 后重启；
  2. 重启后运行一次 `mac_capture_key.py` 抓完密钥（保存在 `~/.wechat-chat-exporter/capture/captured_keys.json`）；
  3. 抓完后可再次进恢复模式执行 `csrutil enable` 重新开启 SIP。只要微信不重装换库，已保存的密钥后续可直接导出，无需再关 SIP。
  4. 若不想动 SIP，也可在登录同一微信并勾选「同步最近消息」的 Windows 电脑上提取。

## 5. 刚发的最新几条消息没导出来？
- 本工具已支持实时解析并合并 SQLite `-wal` 预写日志中的已提交事务帧，无需关闭微信即可读到刚刚发出的群消息。如果某条消息在手机上刚收到、电脑微信还没同步过来，先切到电脑微信点开该群等它刷新出最新消息再跑 `export` 即可。
