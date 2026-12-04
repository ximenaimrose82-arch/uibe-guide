# -*- coding: utf-8 -*-
"""
Muse 桌宠 v1.3 — Windows 常驻置顶小窗口
================================================
作用：用户在电脑上切屏干活时，也能看到 Muse 的新消息提醒。

工作原理
--------
- 本脚本每 90 秒读一次 GitHub API 上的信号文件 notify.json（公开仓库，
  api.github.com 直链；raw.githubusercontent.com 在用户电脑上 TLS 握手超时，
  v1.0/v1.1 的直链走不通，故 v1.2 改走 API）。
- 未登录 API 限额只有 60 次/小时，且按共享 IP 计——用户电脑实测直连和走代理
  都报 403 rate limit exceeded，故 v1.3 支持本地 token：启动时读同目录下的
  github-token.txt（只读权限的 fine-grained token），有就带上
  Authorization: Bearer <token> 请求头，额度变 5000 次/小时；文件不存在或
  为空时不带该请求头，按未登录访问。token 只存在用户电脑本地文件里，
  绝不写进脚本、不进 git、不打印、不记日志。
- API 响应 JSON 里有 "sha"（文件 blob SHA）；只用 sha 做比较：
  sha 变了 = 有新信号。标题恒为"有新消息"，不解析文件内容。
- 条件请求省额度：每次请求带 If-None-Match: <上次 200 返回的 ETag>；
  304 表示无变化（不计入限额），200 表示文件变了，取新 sha、存新 ETag。
- 点一下打开 Muse 网页版，同时把已读 sha 记为当前信号 sha，回到待命状态。

运行环境：Windows + Python 3（tkinter 是标准库，Windows 版 Python 自带）。
启动后是一个无边框圆角胶囊小条，始终置顶，可拖动换位置。
右键菜单：暂停通知 / 恢复通知、声音开 / 关、退出。
连续 3 次轮询失败后显示"离线"（灰点），下次成功自动恢复。

v1.1 改版（2026-12-04）：150x36 深色圆角胶囊（原来 250x68 浅灰方角卡片），
字号 10pt、圆点 10px。圆角实现：overrideredirect + attributes("-transparentcolor")，
Canvas 上画圆角矩形，其余部分透明。
v1.2 改版（2026-12-04）：信号源由 raw 直链改成 GitHub API + ETag 条件请求，
轮询 30 秒改 90 秒，新增离线提示；外观与交互与 v1.1 完全一致。
v1.3 改版（2026-12-04）：支持本地 token 文件 github-token.txt（只读），
解决未登录 API 限流 403；其余与 v1.2 完全一致。
"""

import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser

try:
    import winsound
except Exception:  # 非 Windows 或 winsound 不可用时静默降级
    winsound = None

try:
    import tkinter as tk
except Exception as exc:  # pragma: no cover
    sys.exit("tkinter 不可用: %s" % exc)

# ---- 配置（改这里即可，不用动逻辑）----
SIGNAL_URL = ("https://api.github.com/repos/ximenaimrose82-arch/"
              "uibe-guide/contents/muse-pet/notify.json")
MUSE_URL = "https://muse.ai"
POLL_SECONDS = 90
WIN_W, WIN_H = 150, 36
MARGIN_X, MARGIN_Y = 16, 56  # 距屏幕右、下边缘的距离
OFFLINE_AFTER_FAILURES = 3   # 连续失败几次后显示"离线"

# ---- 颜色 ----
TRANSPARENT = "#ff00ff"  # 透明色（不参与绘制，仅用于抠出圆角）
IDLE_BG = "#222222"
IDLE_DOT = "#2ecc71"
PAUSED_BG = "#3a3a3a"
PAUSED_DOT = "#999999"
OFFLINE_BG = "#3a3a3a"
OFFLINE_DOT = "#999999"
ALERT_BG_A = "#2b2b2b"
ALERT_BG_B = "#4a201c"
ALERT_DOT = "#e74c3c"
TEXT_COLOR = "#ffffff"
FONT = ("Microsoft YaHei", 10, "bold")


def _is_sha(text):
    """40 位十六进制 blob SHA 才认；旧格式的 ISO 时间戳直接不要。"""
    return (isinstance(text, str) and len(text) == 40
            and all(c in "0123456789abcdef" for c in text.lower()))


def _load_token(base_dir):
    """读同目录下的 github-token.txt，去掉首尾空白后返回；文件不存在、
    为空或读失败时返回空字符串。token 只放内存，绝不打印、不记日志。"""
    try:
        with open(os.path.join(base_dir, "github-token.txt"),
                  "r", encoding="utf-8") as f:
            return f.read().strip()
    except Exception:
        return ""


class Pet:
    def __init__(self, root, signal_url=SIGNAL_URL, state_path=None,
                 poll_seconds=POLL_SECONDS):
        self.root = root
        self.signal_url = signal_url
        self.poll_seconds = poll_seconds
        self.state_path = state_path or os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "muse-pet-state.json")
        self.state = "idle"          # idle | alert | paused | offline
        self.signal_sha = None       # 最近一次读到的信号 sha
        self.last_seen_sha = None    # 本地已读的信号 sha
        self.etag = None             # 上次 200 响应返回的 ETag
        self.token = _load_token(os.path.dirname(os.path.abspath(__file__)))
        self._fail_count = 0         # 连续轮询失败次数
        self.paused = False
        self.sound = True
        self._blink_phase = False
        self._drag = None
        self._load_state()
        self._build_ui()
        if self.paused:
            self._show_paused()

    # ---------- 状态文件 ----------
    def _load_state(self):
        try:
            with open(self.state_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            sha = data.get("last_seen_sha")
            if _is_sha(sha):
                self.last_seen_sha = sha.lower()
            # 旧格式的 last_seen 是 ISO 时间戳，直接忽略，不做迁移
            etag = data.get("etag")
            if isinstance(etag, str) and etag:
                self.etag = etag
            self.paused = bool(data.get("paused", False))
            self.sound = bool(data.get("sound", True))
        except Exception:
            pass

    def _save_state(self):
        try:
            data = {
                "last_seen_sha": self.last_seen_sha,
                "etag": self.etag,
                "paused": self.paused,
                "sound": self.sound,
            }
            with open(self.state_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    # ---------- 界面 ----------
    def _round_rect(self, x1, y1, x2, y2, r, **kw):
        """Canvas 上画圆角矩形（smooth 多边形近似圆角）。"""
        points = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r,
                  x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2,
                  x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
        return self.canvas.create_polygon(points, smooth=True, **kw)

    def _build_ui(self):
        r = self.root
        r.overrideredirect(True)
        r.attributes("-topmost", True)
        r.attributes("-transparentcolor", TRANSPARENT)
        r.configure(bg=TRANSPARENT)
        r.geometry("%dx%d" % (WIN_W, WIN_H))
        r.update_idletasks()
        sw, sh = r.winfo_screenwidth(), r.winfo_screenheight()
        r.geometry("+%d+%d" % (sw - WIN_W - MARGIN_X, sh - WIN_H - MARGIN_Y))

        self.canvas = tk.Canvas(r, width=WIN_W, height=WIN_H,
                                bg=TRANSPARENT, highlightthickness=0)
        self.canvas.pack()
        # 圆角胶囊底（半径 = 高的一半，即药丸形）
        self._bg_id = self._round_rect(0, 0, WIN_W, WIN_H, WIN_H // 2,
                                       fill=IDLE_BG, outline=IDLE_BG)
        # 圆点：直径 10px，居左，垂直居中
        self._dot_id = self.canvas.create_oval(11, 13, 21, 23,
                                               fill=IDLE_DOT, outline=IDLE_DOT)
        # 文字
        self._text_id = self.canvas.create_text(28, WIN_H // 2, text="待命",
                                                fill=TEXT_COLOR, anchor="w",
                                                font=FONT)

        for w in (r, self.canvas):
            w.bind("<ButtonPress-1>", self._on_press)
            w.bind("<B1-Motion>", self._on_drag)
            w.bind("<ButtonRelease-1>", self._on_release)
            w.bind("<Button-3>", self._on_right_click)

    def _set_colors(self, bg, dot_color):
        self.canvas.itemconfig(self._bg_id, fill=bg, outline=bg)
        self.canvas.itemconfig(self._dot_id, fill=dot_color, outline=dot_color)

    # ---------- 状态切换 ----------
    def _show_idle(self):
        self.state = "idle"
        self._blink_phase = False
        self._set_colors(IDLE_BG, IDLE_DOT)
        self.canvas.itemconfig(self._text_id, text="待命")

    def _show_paused(self):
        self.state = "paused"
        self._blink_phase = False
        self._set_colors(PAUSED_BG, PAUSED_DOT)
        self.canvas.itemconfig(self._text_id, text="已暂停")

    def _show_offline(self):
        self.state = "offline"
        self._blink_phase = False
        self._set_colors(OFFLINE_BG, OFFLINE_DOT)
        self.canvas.itemconfig(self._text_id, text="离线")

    def _show_alert(self, title):
        if self.state != "alert":
            self.state = "alert"
            self._blink_phase = False
            self._beep()
        self.canvas.itemconfig(self._text_id, text=title or "有新消息")
        self._blink()

    def _blink(self):
        """提醒状态下轻微闪烁（深色系内小幅变化）；回到待命/暂停即停止。"""
        if self.state != "alert":
            return
        self._blink_phase = not self._blink_phase
        bg = ALERT_BG_A if self._blink_phase else ALERT_BG_B
        self._set_colors(bg, ALERT_DOT)
        self.root.after(600, self._blink)

    def _beep(self):
        if not self.sound or winsound is None:
            return

        def _play():
            try:
                winsound.Beep(880, 200)
                time.sleep(0.12)
                winsound.Beep(1318, 250)
            except Exception:
                pass

        threading.Thread(target=_play, daemon=True).start()

    # ---------- 信号轮询 ----------
    def _fetch_signal(self):
        """读 GitHub API 上的信号文件，只比 sha。

        返回 (status, sha, etag)：
        - ("changed", sha, etag)：200，文件变了
        - ("unchanged", None, None)：304，无变化
        - ("error", None, None)：异常或非 200/304 状态（含 403 限流）
        """
        headers = {"User-Agent": "muse-pet/1.3",
                   "Accept": "application/vnd.github+json"}
        if self.token:
            # 本地 token 文件有内容才带；无 token 时按未登录访问
            headers["Authorization"] = "Bearer " + self.token
        if self.etag:
            headers["If-None-Match"] = self.etag
        req = urllib.request.Request(self.signal_url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return "changed", data.get("sha"), resp.headers.get("ETag")
        except urllib.error.HTTPError as e:
            if e.code == 304:
                return "unchanged", None, None
            return "error", None, None
        except Exception:
            return "error", None, None

    def poll_once(self):
        """单次轮询并刷新状态；返回 'alert' / 'idle' / 'paused' / 'error'。"""
        status, sha, etag = self._fetch_signal()
        if status == "error":
            self._fail_count += 1
            if self._fail_count >= OFFLINE_AFTER_FAILURES:
                self.root.after(0, self._show_offline)
            return "error"
        self._fail_count = 0
        was_offline = (self.state == "offline")

        if status == "changed":
            if etag:
                self.etag = etag
            self.signal_sha = sha
            if self.last_seen_sha is None:
                # 首次运行 / 旧格式迁移：以当前 sha 为基线，不误报
                self.last_seen_sha = sha
                self._save_state()
                if was_offline:
                    self.root.after(0, self._show_idle)
                return "idle"
            if self.paused:
                if was_offline:
                    self.root.after(0, self._show_paused)
                return "paused"
            if sha != self.last_seen_sha:
                self.root.after(0, lambda: self._show_alert("有新消息"))
                return "alert"
            if was_offline:
                self.root.after(0, self._show_idle)
            return "idle"

        # status == "unchanged" (304)：信号没变
        if self.paused:
            if was_offline:
                self.root.after(0, self._show_paused)
            return "paused"
        if self.state == "alert":
            return "alert"
        if (self.signal_sha is not None and self.last_seen_sha is not None
                and self.signal_sha != self.last_seen_sha):
            # 离线期间攒下的未读信号仍在，恢复后重新提醒
            self.root.after(0, lambda: self._show_alert("有新消息"))
            return "alert"
        if was_offline:
            self.root.after(0, self._show_idle)
        return "idle"

    def start_polling(self):
        def _loop():
            while True:
                try:
                    self.poll_once()
                except Exception:
                    pass
                time.sleep(self.poll_seconds)

        threading.Thread(target=_loop, daemon=True).start()

    # ---------- 交互 ----------
    def _on_press(self, event):
        self._drag = (event.x_root, event.y_root,
                      self.root.winfo_x(), self.root.winfo_y(),
                      False)

    def _on_drag(self, event):
        if not self._drag:
            return
        x0, y0, wx, wy, _ = self._drag
        dx, dy = event.x_root - x0, event.y_root - y0
        if abs(dx) + abs(dy) > 5:
            self._drag = (x0, y0, wx, wy, True)
            self.root.geometry("+%d+%d" % (wx + dx, wy + dy))

    def _on_release(self, event):
        if self._drag and not self._drag[4]:
            self._on_click()
        self._drag = None

    def _on_click(self):
        # 点开 Muse，同时把已读 sha 记到信号 sha，清回待命
        if self.signal_sha is not None:
            self.last_seen_sha = self.signal_sha
            self._save_state()
        try:
            webbrowser.open(MUSE_URL)
        except Exception:
            pass
        if self.state == "offline":
            self._show_offline()  # 还离线着，点完仍显示离线
        elif self.paused:
            self._show_paused()
        else:
            self._show_idle()

    def _on_right_click(self, event):
        menu = tk.Menu(self.root, tearoff=0)
        menu.add_command(
            label="恢复通知" if self.paused else "暂停通知",
            command=self._toggle_pause)
        menu.add_command(
            label="声音：关" if self.sound else "声音：开",
            command=self._toggle_sound)
        menu.add_separator()
        menu.add_command(label="退出", command=self._quit)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _toggle_pause(self):
        self.paused = not self.paused
        self._save_state()
        if self.paused:
            self._show_paused()
        else:
            self._show_idle()

    def _toggle_sound(self):
        self.sound = not self.sound
        self._save_state()

    def _quit(self):
        self._save_state()
        self.root.destroy()


def single_instance_lock(lock_path):
    """单实例锁：已有实例在跑时返回 None（调用方直接退出）。"""
    try:
        import msvcrt
        f = open(lock_path, "w")
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        return f
    except Exception:
        return None


def main():
    base = os.path.dirname(os.path.abspath(__file__))
    lock = single_instance_lock(os.path.join(base, "muse-pet.lock"))
    if lock is None:
        sys.exit(0)  # 已有实例在运行，静默退出
    root = tk.Tk()
    root.title("Muse 桌宠")
    pet = Pet(root)
    pet.start_polling()
    root.mainloop()


if __name__ == "__main__":
    main()
