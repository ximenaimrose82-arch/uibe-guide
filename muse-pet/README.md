# Muse 桌宠（muse-pet/）

Windows 常驻置顶小窗口：Muse 有新消息时，右下角小卡片变红点提醒，
点一下打开 Muse 网页版。

- `muse-pet.py`：桌宠脚本（Python + tkinter，无任何密码/token）
- `notify.json`：信号文件，只有 `updated_at` 时间戳和一个泛称标题，
  不含任何敏感内容。Muse 发新消息时更新这个文件的时间戳，桌宠
  30 秒内读到并提醒。
- 本目录与桌宠功能无关的其他内容互不干扰。
