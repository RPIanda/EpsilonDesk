#!/usr/bin/env python3
"""WSLg 终端样式验证窗（GTK4）——edesk 定稿配色 + 真 shell 执行。

取色一律来自 web/desk/css/tokens.css + components.css（W-4 .term 组件）：
  桌面夜色层  bg #1a1b26 / ink #c0caf5 / accent #7aa2f7 / muted #a9b1d6
  终端屏面    color-mix(ink 4%) 折算实色 #21222f
  光标        accent 描边 + 28% 填充，1.15s steps 闪烁（575ms 半周期）
  字体        IBM Plex Mono → DejaVu Sans Mono，14px（10.5pt）
无可见顶栏：set_titlebar 挂一条与屏面同色的 12px 隐形拖拽条（GTK4 拖动
必须走 titlebar），双击切换最大化。

执行模型：pty 常驻 bash（--norc、+m、termios 预关回显），PS1 交给 bash 真
渲染（\\u@\\h:\\w\\$，cwd 随 cd 实时变=交互原生态）；提示符无尾换行，故留在
_buf 作输入行前缀，Enter 时并入回显行入历史再清空。输出经 GLib io_add_watch
异步读回、剥 ANSI 后逐行入历史；会话状态（cd/export）跨命令保留。
Ctrl+C 发 ETX，Ctrl+D 发 EOF，exit 关窗。
"""
import fcntl
import os
import pty
import re
import subprocess
import sys
import termios

os.environ.setdefault("LIBGL_ALWAYS_SOFTWARE", "1")

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

CSS = """
.winbg { background: #21222f; }
.drag { background: #21222f; min-height: 12px; padding: 0; }
.body { background: #21222f; padding: 4px 10px 10px 10px; }
scrolledwindow { background: #21222f; }
label {
  font-family: "IBM Plex Mono", "DejaVu Sans Mono", monospace;
  font-size: 10.5pt;
}
.hist { color: #c0caf5; }
.note { color: #a9b1d6; }
.cursor {
  background: rgba(122, 162, 247, 0.28);
  border: 1px solid #7aa2f7;
  min-width: 8px;
  min-height: 17px;
}
"""

# 提示符由 bash 自己吐（PS1=\u@\h:\w\$），cwd 随 cd 实时变（交互原生态）。
# 这里只把它拆成 user@host / 路径 / 提示符三段上 edesk 的色：
#   user@host=accent 强调，路径=muted 次级，$#=ink 正文
PROMPT_RE = re.compile(r"^(?P<uh>[^:]+):(?P<path>.*?)(?P<pc>[\$#]) $")


def prompt_markup(text):
    m = PROMPT_RE.match(text)
    if not m:
        return GLib.markup_escape_text(text)
    uh = GLib.markup_escape_text(m.group("uh"))
    path = GLib.markup_escape_text(m.group("path"))
    pc = GLib.markup_escape_text(m.group("pc"))
    return (
        f'<span foreground="#7aa2f7" weight="bold">{uh}</span>'
        f'<span foreground="#a9b1d6">:</span>'
        f'<span foreground="#a9b1d6">{path}</span>'
        f'<span foreground="#c0caf5">{pc}</span> '
    )

# CSI / OSC 转义与回车符：渲染前剥除（\r\n 归一为 \n， lone \r 覆写忽略）
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[=>]|\r")

MAX_LINES = 500


class TermWin(Gtk.ApplicationWindow):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.set_title("EpsilonDesk: ~")
        self.set_default_size(900, 520)
        self.add_css_class("winbg")
        self.typed = ""
        self._cur_on = True
        self._buf = ""
        self._prompt_text = ""
        self.dead = False

        # 隐形拖拽条：与屏面同色，视觉上只是顶部留白，实际是 CSD titlebar
        drag = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        drag.add_css_class("drag")
        self.set_titlebar(drag)
        ges = Gtk.GestureClick.new()
        ges.connect("pressed", self._on_bar_press)
        drag.add_controller(ges)

        self.scroller = Gtk.ScrolledWindow()
        self.scroller.add_css_class("winbg")
        self.scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        body.add_css_class("body")
        self.history = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        body.append(self.history)

        self.prompt_line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        self.prompt_lbl = Gtk.Label(label="")
        self.prompt_lbl.set_markup(prompt_markup(""))
        self.prompt_lbl.set_halign(Gtk.Align.START)
        self.input_lbl = Gtk.Label(label="")
        self.input_lbl.set_halign(Gtk.Align.START)
        self.input_lbl.add_css_class("hist")
        self.cursor = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.cursor.add_css_class("cursor")
        self.prompt_line.append(self.prompt_lbl)
        self.prompt_line.append(self.input_lbl)
        self.prompt_line.append(self.cursor)
        body.append(self.prompt_line)

        self.scroller.set_child(body)
        self.set_child(self.scroller)

        kc = Gtk.EventControllerKey.new()
        kc.connect("key-pressed", self._on_key)
        self.add_controller(kc)
        GLib.timeout_add(575, self._blink)
        self.connect("close-request", self._on_close)

        self._spawn_shell()

    # ---- 真 shell ---------------------------------------------------------
    def _spawn_shell(self):
        master, slave = pty.openpty()
        # 预关回显：键入文本由本窗自绘，pty 回显必须关，否则与自绘重复。
        try:
            attrs = termios.tcgetattr(slave)
            attrs[3] = attrs[3] & ~termios.ECHO
            termios.tcsetattr(slave, termios.TCSANOW, attrs)
        except termios.error:
            pass
        # PS1 交给 bash 真渲染（\w 随 cd 变）；把 slave 设成子进程控制终端，
        # job control 才能正常初始化，去掉「cannot set terminal process group /
        # no job control」启动噪声（交互原生态）。
        env = dict(os.environ, PS1=r"\u@\h:\w\$ ", PS2="> ", TERM="dumb")
        self.proc = subprocess.Popen(
            ["bash", "--norc", "--noprofile", "-i"],
            stdin=slave, stdout=slave, stderr=slave,
            env=env, cwd=os.path.expanduser("~"), close_fds=True,
            preexec_fn=self._child_setup,
        )
        os.close(slave)
        self.master = master
        GLib.io_add_watch(master, GLib.IO_IN | GLib.IO_HUP, self._on_output)

    @staticmethod
    def _child_setup():
        os.setsid()
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)

    def _on_output(self, _src, cond):
        if cond & GLib.IO_HUP:
            self.dead = True
            self._push_line("[shell 已退出]", css="note")
            return False
        try:
            data = os.read(self.master, 4096)
        except OSError:
            self.dead = True
            self._push_line("[shell 已退出]", css="note")
            return False
        if not data:
            self.dead = True
            return False
        self._buf += ANSI_RE.sub("", data.decode("utf-8", "replace"))
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            self._push_line(line)
        self._sync_prompt()
        return True

    def _sync_prompt(self):
        # 未换行的余留就是 bash 刚吐的提示符（无尾换行）；命令输出的残行
        # 不匹配提示符形状，保持上一次提示符不动，等换行到齐再入历史。
        if self._buf == "" or PROMPT_RE.match(self._buf):
            self._prompt_text = self._buf
            self.prompt_lbl.set_markup(prompt_markup(self._prompt_text))
            m = PROMPT_RE.match(self._prompt_text)
            if m:
                self.set_title(f"EpsilonDesk: {m.group('path')}")

    def _consume_prompt(self):
        # 提示符已并入回显行入历史；清空余留，防命令输出与旧提示符粘连。
        self._buf = ""
        self._prompt_text = ""
        self.prompt_lbl.set_markup(prompt_markup(""))

    def _push_line(self, text, css="hist"):
        lbl = Gtk.Label(label=text)
        lbl.set_halign(Gtk.Align.START)
        lbl.add_css_class(css)
        self.history.append(lbl)
        while self.history.get_first_child() is not None and \
                len(list(self.history)) > MAX_LINES:
            self.history.remove(self.history.get_first_child())
        GLib.idle_add(self._scroll_bottom)

    def _scroll_bottom(self):
        adj = self.scroller.get_vadjustment()
        adj.set_value(adj.get_upper() - adj.get_page_size())
        return False

    def _send(self, data):
        if self.dead:
            return
        try:
            os.write(self.master, data)
        except OSError:
            self.dead = True

    def _on_close(self, _win):
        if self.proc.poll() is None:
            self.proc.terminate()
        return False

    # ---- 界面 -------------------------------------------------------------
    def _toggle_max(self):
        if self.is_maximized():
            self.unmaximize()
        else:
            self.maximize()

    def _on_bar_press(self, _ges, n_press, _x, _y):
        if n_press == 2:
            self._toggle_max()

    def _blink(self):
        self._cur_on = not self._cur_on
        self.cursor.set_opacity(1.0 if self._cur_on else 0.0)
        return True

    def _on_key(self, _ctl, keyval, _keycode, state):
        name = Gdk.keyval_name(keyval)
        if state & Gdk.ModifierType.CONTROL_MASK and name in ("c", "C"):
            echo = Gtk.Label(label="")
            echo.set_markup(
                prompt_markup(self._prompt_text)
                + GLib.markup_escape_text(self.typed) + "^C"
            )
            echo.set_halign(Gtk.Align.START)
            echo.add_css_class("hist")
            self.history.append(echo)
            self.typed = ""
            self.input_lbl.set_label("")
            self._consume_prompt()
            self._send(b"\x03")
            return True
        if state & Gdk.ModifierType.CONTROL_MASK and name in ("d", "D"):
            self._send(b"\x04")
            return True
        if name in ("Return", "KP_Enter"):
            line = self.typed
            echo = Gtk.Label(label="")
            echo.set_markup(
                prompt_markup(self._prompt_text) + GLib.markup_escape_text(line)
            )
            echo.set_halign(Gtk.Align.START)
            echo.add_css_class("hist")
            self.history.append(echo)
            GLib.idle_add(self._scroll_bottom)
            self.typed = ""
            self.input_lbl.set_label("")
            self._consume_prompt()
            if line.strip() == "exit":
                self._send(b"exit\n")
                GLib.timeout_add(300, lambda _u: (self.close(), False)[1])
                return True
            self._send((line + "\n").encode())
            return True
        if name in ("BackSpace", "Delete"):
            self.typed = self.typed[:-1]
            self.input_lbl.set_label(self.typed)
            return True
        uni = Gdk.keyval_to_unicode(keyval)
        if uni and uni >= 32:
            self.typed += chr(uni)
            self.input_lbl.set_label(self.typed)
            return True
        return False


class App(Gtk.Application):
    def do_activate(self):
        provider = Gtk.CssProvider.new()
        data = CSS.encode()
        provider.load_from_data(data, len(data))
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        win = TermWin(application=self)
        win.present()


def main():
    app = App(application_id="org.edesk.wslg.termwin",
              flags=Gio.ApplicationFlags.FLAGS_NONE)
    sys.exit(app.run(sys.argv))


if __name__ == "__main__":
    main()
