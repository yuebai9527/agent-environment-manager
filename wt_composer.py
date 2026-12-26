"""Desktop input for a single workbench-owned Windows Terminal pane."""

import base64
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path, PureWindowsPath
import queue
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import uuid

from agent_windows import COMPOSER_SELECTED_PROPERTY, COMPOSER_TARGET_PROPERTY, WindowsDesktop
from wt_attachments import AttachmentStrip
from wt_delivery import valid_submission
from wt_messages import MessageHistory
from wt_toast import COMPOSER_BACKGROUND, COMPOSER_BORDER, COMPOSER_TEXT, EMOJI_SIZE, TerminalToast, emoji_rgb


ULONG_PTR = wintypes.WPARAM


class KeyboardInput(ctypes.Structure):
    _fields_ = [("vk", wintypes.WORD), ("scan", wintypes.WORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("extra", ULONG_PTR)]


class InputData(ctypes.Union):
    _fields_ = [("key", KeyboardInput), ("mouse", ctypes.c_byte * (32 if ctypes.sizeof(ctypes.c_void_p) == 8 else 24))]


class Input(ctypes.Structure):
    _fields_ = [("kind", wintypes.DWORD), ("data", InputData)]


class MonitorInfo(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("monitor", wintypes.RECT), ("work", wintypes.RECT),
                ("flags", wintypes.DWORD)]


def monitor_work_area(x, y):
    user = ctypes.windll.user32
    user.MonitorFromPoint.argtypes = (wintypes.POINT, wintypes.DWORD)
    user.MonitorFromPoint.restype = wintypes.HMONITOR
    user.GetMonitorInfoW.argtypes = (wintypes.HMONITOR, ctypes.POINTER(MonitorInfo))
    info = MonitorInfo(ctypes.sizeof(MonitorInfo))
    monitor = user.MonitorFromPoint(wintypes.POINT(x, y), 2)
    return info.work if user.GetMonitorInfoW(monitor, ctypes.byref(info)) else None


def visible_position(x, y, width, height, below=None):
    area = monitor_work_area(x, y)
    if area:
        if x + width > area.right:
            lower = below if below is not None else y + 34
            y = lower if lower + height <= area.bottom else y - height - 8
        return max(area.left, min(x, area.right - width)), max(area.top, min(y, area.bottom - height))
    return x, y


def notification_position(editor, width, height):
    x, y, editor_width, editor_height = editor
    area = monitor_work_area(x + editor_width // 2, y + editor_height // 2)
    left = x + (editor_width - width) // 2
    top = y + (editor_height - height) // 2
    if not area:
        return left, top
    return max(area.left, min(left, area.right - width)), max(area.top, min(top, area.bottom - height))


def keys_for(text):
    data = text.encode("utf-16-le")
    return [(0, int.from_bytes(data[index:index + 2], "little"), flags)
            for index in range(0, len(data), 2) for flags in (4, 6)]


def send_keys(keys):
    items = (Input * len(keys))(*(Input(1, InputData(key=KeyboardInput(vk, scan, flags, 0, 0)))
                                   for vk, scan, flags in keys))
    send = ctypes.windll.user32.SendInput
    send.argtypes = (wintypes.UINT, ctypes.POINTER(Input), ctypes.c_int)
    return send(len(items), items, ctypes.sizeof(Input)) == len(items)


def set_clipboard_text(owner, text):
    user = ctypes.windll.user32
    kernel = ctypes.windll.kernel32
    user.OpenClipboard.argtypes = (wintypes.HWND,)
    user.SetClipboardData.argtypes = (wintypes.UINT, wintypes.HANDLE)
    user.SetClipboardData.restype = wintypes.HANDLE
    kernel.GlobalAlloc.argtypes = (wintypes.UINT, ctypes.c_size_t)
    kernel.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel.GlobalLock.argtypes = (wintypes.HGLOBAL,)
    kernel.GlobalLock.restype = ctypes.c_void_p
    kernel.GlobalUnlock.argtypes = (wintypes.HGLOBAL,)
    kernel.GlobalFree.argtypes = (wintypes.HGLOBAL,)
    data = (text + "\0").encode("utf-16-le")
    handle = kernel.GlobalAlloc(2, len(data))  # GMEM_MOVEABLE
    if not handle:
        return False
    try:
        address = kernel.GlobalLock(handle)
        if not address:
            return False
        ctypes.memmove(address, data, len(data))
        kernel.GlobalUnlock(handle)
        if not user.OpenClipboard(owner):
            return False
        try:
            if not user.EmptyClipboard() or not user.SetClipboardData(13, handle):  # CF_UNICODETEXT
                return False
            handle = None
            return True
        finally:
            user.CloseClipboard()
    finally:
        if handle:
            kernel.GlobalFree(handle)


def clipboard_file_paths():
    user = ctypes.windll.user32
    file_drop = 15  # CF_HDROP, as used by Windows Explorer's Copy action.
    if not user.IsClipboardFormatAvailable(file_drop) or not user.OpenClipboard(None):
        return []
    try:
        user.GetClipboardData.argtypes = (wintypes.UINT,)
        user.GetClipboardData.restype = wintypes.HANDLE
        handle = user.GetClipboardData(file_drop)
        return file_drop_paths(handle) if handle else []
    finally:
        user.CloseClipboard()


def file_drop_paths(handle):
    query = ctypes.windll.shell32.DragQueryFileW
    query.argtypes = (wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT)
    query.restype = wintypes.UINT
    paths = []
    for index in range(query(handle, 0xffffffff, None, 0)):
        length = query(handle, index, None, 0)
        if length:
            buffer = ctypes.create_unicode_buffer(length + 1)
            if query(handle, index, buffer, len(buffer)) and PureWindowsPath(buffer.value).is_absolute():
                paths.append(buffer.value)
    return paths


PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def complete_png(data):
    if not data.startswith(PNG_SIGNATURE) or data[12:16] != b"IHDR":
        return None
    offset = len(PNG_SIGNATURE)
    while offset + 12 <= len(data):
        size = int.from_bytes(data[offset:offset + 4], "big")
        end = offset + size + 12
        if end > len(data):
            break
        if size == 0 and data[offset + 4:offset + 8] == b"IEND":
            return data[:end]
        offset = end
    return None


def clipboard_png_bytes():
    user = ctypes.windll.user32
    kernel = ctypes.windll.kernel32
    user.RegisterClipboardFormatW.argtypes = (wintypes.LPCWSTR,)
    user.RegisterClipboardFormatW.restype = wintypes.UINT
    png_format = user.RegisterClipboardFormatW("PNG")
    bitmap_formats = (2, 8, 17)  # CF_BITMAP, CF_DIB, CF_DIBV5
    has_png = png_format and user.IsClipboardFormatAvailable(png_format)
    if not has_png and not any(user.IsClipboardFormatAvailable(kind) for kind in bitmap_formats):
        return None
    sequence = user.GetClipboardSequenceNumber()
    if has_png and user.OpenClipboard(None):
        try:
            user.GetClipboardData.argtypes = (wintypes.UINT,)
            user.GetClipboardData.restype = wintypes.HANDLE
            kernel.GlobalSize.argtypes = (wintypes.HGLOBAL,)
            kernel.GlobalSize.restype = ctypes.c_size_t
            kernel.GlobalLock.argtypes = (wintypes.HGLOBAL,)
            kernel.GlobalLock.restype = ctypes.c_void_p
            kernel.GlobalUnlock.argtypes = (wintypes.HGLOBAL,)
            handle = user.GetClipboardData(png_format)
            if handle:
                size = kernel.GlobalSize(handle)
                address = kernel.GlobalLock(handle)
                if address:
                    try:
                        image = complete_png(ctypes.string_at(address, size))
                        if image:
                            return image
                    finally:
                        kernel.GlobalUnlock(handle)
        finally:
            user.CloseClipboard()
    # Some capture tools only provide a Windows bitmap.
    command = """
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
$image = [Windows.Forms.Clipboard]::GetImage()
if ($null -eq $image) { exit 1 }
$stream = [IO.MemoryStream]::new()
try {
    $image.Save($stream, [Drawing.Imaging.ImageFormat]::Png)
    $stream.WriteTo([Console]::OpenStandardOutput())
} finally {
    $stream.Dispose()
    $image.Dispose()
}
"""
    try:
        converted = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-STA", "-Command", command],
                                   capture_output=True, timeout=5, creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise OSError("Could not read the clipboard image") from exc
    image = complete_png(converted.stdout) if converted.returncode == 0 else None
    if (not image
            or user.GetClipboardSequenceNumber() != sequence):
        raise OSError("Could not read the clipboard image")
    return image


def save_clipboard_screenshot(root):
    image = clipboard_png_bytes()
    if image is None:
        return None
    directory = root / "data" / "screenshots" / time.strftime("%Y-%m-%d")
    directory.mkdir(parents=True, exist_ok=True)
    path = None
    try:
        with tempfile.NamedTemporaryFile(dir=directory, prefix="screenshot-", suffix=".png", delete=False) as stream:
            path = Path(stream.name)
            stream.write(image)
    except OSError:
        if path:
            path.unlink(missing_ok=True)
        raise
    return str(path)


def pane_signature(hwnd):
    """Read a fingerprint of the focused, unambiguous terminal pane."""
    command = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$ae = [Windows.Automation.AutomationElement]
$scope = [Windows.Automation.TreeScope]::Descendants
$window = $ae::FromHandle([IntPtr]__HWND__)
$tabs = [Windows.Automation.PropertyCondition]::new($ae::ControlTypeProperty, [Windows.Automation.ControlType]::TabItem)
if ($window.FindAll($scope, $tabs).Count -gt 1) { return }
$focused = $ae::FocusedElement
if ($null -eq $focused) { return }
$walker = [Windows.Automation.TreeWalker]::RawViewWalker
$element = $focused
while ($element -and $element.Current.NativeWindowHandle -ne __HWND__) { $element = $walker.GetParent($element) }
if (-not $element -or $element.Current.NativeWindowHandle -ne __HWND__) { return }
$textAreas = [Windows.Automation.PropertyCondition]::new($ae::AutomationIdProperty, 'Text Area')
if ($window.FindAll($scope, $textAreas).Count -gt 1) { return }
$pattern = $null
if (($focused.Current.AutomationId -ne 'Text Area' -and $focused.Current.ClassName -ne 'TermControl') -or
    -not $focused.TryGetCurrentPattern([Windows.Automation.TextPattern]::Pattern, [ref]$pattern)) { return }
$text = ($pattern.GetVisibleRanges() | ForEach-Object { $_.GetText(32768) }) -join [char]10
$hash = [Security.Cryptography.SHA256]::Create()
[Convert]::ToBase64String($hash.ComputeHash([Text.Encoding]::UTF8.GetBytes($text)))
"""
    command = command.replace("__HWND__", str(hwnd))
    try:
        result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
                                capture_output=True, timeout=3, creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    text = result.stdout.decode("ascii", "ignore").strip()
    return text if result.returncode == 0 and re.fullmatch(r"[A-Za-z0-9+/]{43}=", text) else ""


class TerminalDelivery:
    """Foreground delivery for terminals without a supported Agent binding."""

    def __init__(self, root, target):
        self.root = root
        self.target = target
        self.desktop = WindowsDesktop()

    def checked_paste(self, hwnd, text):
        before = pane_signature(hwnd) if self.is_active(hwnd) else ""
        if not before or not self.is_active(hwnd):
            return None
        delivered = self.paste_terminal(hwnd, text, before)
        if delivered is None and "\n" not in text and self.is_active(hwnd):
            delivered = send_keys(keys_for(text))
        return delivered

    def checked_enter(self, hwnd):
        return (self.is_active(hwnd) and bool(pane_signature(hwnd)) and self.is_active(hwnd)
                and send_keys([(0, 0x1C, 8), (0, 0x1C, 10)]))

    def deliver(self, text):
        hwnd = self.target["hwnd"]
        if not valid_submission(text):
            return "failed"
        delivered = self.checked_paste(hwnd, text)
        if delivered is None:
            return "failed"
        if not delivered:
            return "uncertain"
        time.sleep(.65)
        return "sent" if self.checked_enter(hwnd) else "uncertain"

    def owns_target(self):
        return (self.target and self.desktop.terminal(self.target["hwnd"])
                and self.desktop.owns(self.target["hwnd"], self.target["id"]))

    def focus_target(self):
        return self.owns_target() and self.desktop.focus(self.target["hwnd"])

    def is_active(self, hwnd):
        user = ctypes.windll.user32
        return (self.owns_target() and self.desktop.active_window() == hwnd
                and not any(user.GetAsyncKeyState(key) & 0x8000 for key in (16, 17, 18, 91, 92)))

    def paste_terminal(self, hwnd, text, before):
        ole = ctypes.windll.ole32
        previous = ctypes.c_void_p()
        if ole.OleGetClipboard(ctypes.byref(previous)) < 0:
            return None
        try:
            if not self.is_active(hwnd):
                return None
            user = ctypes.windll.user32
            sequence = None
            try:
                if not set_clipboard_text(self.root.winfo_id(), text):
                    return None
                sequence = user.GetClipboardSequenceNumber()
                if not self.is_active(hwnd):
                    return None
                if not send_keys([(17, 0, 0), (16, 0, 0), (86, 0, 0), (86, 0, 2), (16, 0, 2), (17, 0, 2)]):
                    return False
                after = pane_signature(hwnd)
                if after == before and self.is_active(hwnd):
                    after = pane_signature(hwnd)
                return bool(after and after != before)
            finally:
                if sequence is None or user.GetClipboardSequenceNumber() == sequence:
                    ole.OleSetClipboard(previous)
        finally:
            if previous:
                vtable = ctypes.cast(previous, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
                ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)(vtable[2])(previous)


class Composer(TerminalDelivery):
    WIDTH = 414
    MIN_WIDTH = 320
    MIN_HEIGHT = 155

    def __init__(self, root, layout_path=None):
        self.root = root
        self.desktop = WindowsDesktop()
        self.commands = queue.SimpleQueue()
        self.drafts = {}
        self.unsaved_drafts = set()
        self.draft_timer = self.pointer_timer = None
        self.draft_deadline = None
        self.target = None
        self.dismiss = None
        self.pending_submit = None
        self.jobs = {}
        self.toast_anchor = None
        self.notification = TerminalToast()
        self.delivery_warnings = TerminalToast("ProxyDeskDeliveryWarning")
        self.reply_notification = TerminalToast("ProxyDeskAgentReplyToast")
        self.wrapper = None
        self.pointer = None
        self.layout_path = layout_path
        self.workspace = layout_path.parent if layout_path else Path(__file__).resolve().parent
        self.history = MessageHistory(self.workspace)
        self.submission = None
        self.layouts = self.load_layouts()
        self.layout = {}
        self.gesture = None
        self.busy = False
        root.title("Agent Environment Manager – Terminal input")
        root.withdraw()
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        background, border, text_color = (f"#{tone}" for tone in (COMPOSER_BACKGROUND, COMPOSER_BORDER, COMPOSER_TEXT))
        root.configure(bg=border)
        surface = tk.Frame(root, bg=background, padx=12, pady=9)
        surface.pack(fill="both", expand=True, padx=2, pady=2)
        heading = tk.Frame(surface, bg=background)
        heading.pack(fill="x")
        self.pin_button = tk.Button(heading, font=("Segoe MDL2 Assets", -16),
                                    relief="flat", borderwidth=0, padx=4, pady=2, cursor="hand2",
                                    command=self.toggle_pin)
        self.pin_button.pack(side="right", anchor="n", padx=(6, 0))
        self.emoji_label = tk.Label(heading, bg=background, font=("Segoe UI Emoji", 17), borderwidth=0)
        self.emoji_image = None
        self.title = tk.Label(heading, anchor="w", justify="left", bg=background, fg=text_color,
                              font=("Microsoft YaHei UI", 10, "bold"), wraplength=380)
        self.title.pack(side="left", fill="x", expand=True)
        self.text = tk.Text(surface, height=2, width=42, wrap="word", undo=True, relief="flat", padx=9, pady=7,
                            spacing1=2, spacing2=3, spacing3=2, font=("Microsoft YaHei UI", 12),
                            fg=text_color, bg="#f6faff", insertbackground=border)
        self.text.pack(fill="both", expand=True, pady=(6, 4))
        self.attachments = AttachmentStrip(self, surface)
        footer = tk.Frame(surface, bg=background)
        footer.pack(side="bottom", fill="x", before=self.text)
        grip = tk.Canvas(footer, width=19, height=18, bg=background, highlightthickness=0, cursor="size_nw_se")
        grip.pack(side="right", anchor="s", padx=(5, 0))
        for offset in (0, 4, 8):
            grip.create_line(4 + offset, 15, 16, 3 + offset, fill=border, width=1)
        self.hint = tk.Label(footer, anchor="w", justify="left", bg=background, fg=text_color, wraplength=360)
        self.hint.pack(side="left", fill="x", expand=True)
        self.pin_hint = tk.Label(footer, anchor="w", bg=background, fg=text_color)
        self.pin_button.bind("<Enter>", lambda _: self.pin_hint.place(in_=self.hint, relwidth=1, relheight=1))
        self.pin_button.bind("<Leave>", lambda _: self.pin_hint.place_forget())
        for handle in (heading, self.emoji_label, self.title, grip):
            kind = "size" if handle is grip else "position"
            if kind == "position":
                handle.configure(cursor="fleur")
            handle.bind("<ButtonPress-1>", lambda event, kind=kind: self.begin_gesture(event, kind))
            handle.bind("<B1-Motion>", self.move_gesture)
            handle.bind("<ButtonRelease-1>", self.end_gesture)
        grip.bind("<Double-Button-1>", self.reset_size)
        self.text.bind("<Return>", lambda event: self.submit(event) if self.background() else "break")
        self.text.bind("<KeyRelease-Return>", lambda event: "break" if self.background() else self.submit(event))
        self.text.bind("<Shift-Return>", lambda _: None)
        self.text.bind("<Shift-KeyRelease-Return>", lambda _: "break")
        self.text.bind("<<Paste>>", self.paste)
        self.text.bind("<<Modified>>", self.text_changed)
        root.bind("<Alt-p>", self.toggle_pin)
        root.bind("<Escape>", lambda _: self.hide())
        root.bind("<Leave>", self.on_leave)
        root.bind("<Enter>", self.on_enter)
        root.bind("<<WorkbenchCommand>>", self.poll_commands)
        threading.Thread(target=self.read_commands, daemon=True).start()

    def load_layouts(self):
        if self.layout_path:
            try:
                value = json.loads(self.layout_path.read_text("utf-8"))
                if isinstance(value, dict):
                    return value
            except (OSError, ValueError):
                pass
        return {}

    def save_layout(self):
        if not self.target:
            return
        identifier = self.target["id"]
        if self.layouts.get(identifier, {}) == self.layout:
            return
        if self.layout:
            self.layouts[identifier] = dict(self.layout)
        else:
            self.layouts.pop(identifier, None)
        if not self.layout_path:
            return
        pending = None
        try:
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=self.layout_path.parent,
                                             prefix=".proxy-manager-layout-", delete=False) as stream:
                pending = Path(stream.name)
                json.dump(self.layouts, stream, separators=(",", ":"))
            os.replace(pending, self.layout_path)
        except OSError:
            if pending:
                try:
                    pending.unlink(missing_ok=True)
                except OSError:
                    pass

    def read_commands(self):
        try:
            for line in sys.stdin.buffer:
                self.commands.put(json.loads(line))
                self.root.event_generate("<<WorkbenchCommand>>", when="tail")
        finally:
            self.commands.put(None)
            self.root.event_generate("<<WorkbenchCommand>>", when="tail")

    def poll_commands(self, _=None):
        while not self.commands.empty():
            target = self.commands.get()
            if target is None:
                self.hide(restore=False)
                self.notification.close_all()
                self.delivery_warnings.close_all()
                self.reply_notification.close_all()
                self.root.destroy()
                return
            if target.get("notification") == "delivery":
                self.delivery_result(target)
            elif target.get("notification") == "reply":
                self.show_reply_notification(target)
            elif target.get("notification") == "forget":
                if self.target and self.target["id"] == target["id"]:
                    self.hide(restore=False, keep=False)
                self.drafts.pop(target["id"], None)
                self.unsaved_drafts.discard(target["id"])
            else:
                self.show(target)

    def update_pin(self):
        pinned = self.layout.get("pinned", False)
        self.pin_button.configure(text="\ue842" if pinned else "\ue840",
                                  bg="#2055a5" if pinned else "#eaf3ff", fg="white" if pinned else "#17467f",
                                  activebackground="#174685" if pinned else "#ffffff",
                                  activeforeground="white" if pinned else "#103f93")
        if self.target["english"]:
            label = "Unpin input" if pinned else "Keep input open"
        else:
            label = "取消固定，移开鼠标自动收起" if pinned else "固定输入框，移开鼠标保持显示"
        self.pin_hint.configure(text=label + "  ·  Alt+P")

    def toggle_pin(self, _=None):
        if not self.target or self.busy:
            return "break"
        self.on_enter(None)
        if self.layout.get("pinned"):
            del self.layout["pinned"]
        else:
            self.layout["pinned"] = True
        self.update_pin()
        self.save_layout()
        self.text.focus_set()
        if self.pointer_timer is not None:
            self.root.after_cancel(self.pointer_timer)
        self.pointer = None
        self.track_pointer()
        return "break"

    def track_pointer(self):
        self.pointer_timer = None
        if not self.target or self.busy:
            return
        if self.layout.get("pinned"):
            if not self.owns_target():
                self.hide(restore=False)
                return
            self.pointer_timer = self.root.after(1000, self.track_pointer)
            return
        if not self.gesture and not self.attachments.viewer:
            pointer = self.root.winfo_pointerxy()
            if pointer != self.pointer:
                self.on_leave(None)
            self.pointer = pointer
        self.pointer_timer = self.root.after(40, self.track_pointer)

    def show_reply_notification(self, target):
        hwnd, identifier = target["hwnd"], target["id"]
        if not self.desktop.owns(hwnd, identifier):
            return
        label = "New reply" if target["english"] else "有回复"
        message = " · ".join(part for part in (label, target.get("emoji", ""), target["title"]) if part)
        image = base64.b64decode(target.get("iconImage", ""))
        if len(image) != EMOJI_SIZE * EMOJI_SIZE * 4:
            image = b""
        user = ctypes.windll.user32
        user.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
        bounds = wintypes.RECT()
        if not user.GetWindowRect(hwnd, ctypes.byref(bounds)):
            return
        area = monitor_work_area((bounds.left + bounds.right) // 2, (bounds.top + bounds.bottom) // 2)
        if not area:
            return
        width, height = min(420, area.right - area.left - 24), 54
        if width <= 0:
            return
        def view_reply():
            if self.target and not self.busy:
                self.hide(restore=False)
            if self.desktop.owns(hwnd, identifier) and not self.desktop.focus(hwnd):
                self.desktop.flash_window(hwnd)
        window = self.reply_notification.show(message, "reply", area.right - width - 12, area.bottom - height - 12,
                                              width, height, image, on_click=view_reply)
        if window:
            self.root.after(6000, lambda: self.reply_notification.close(window)
                            if self.reply_notification.handle == window else None)

    def show(self, target):
        if target["id"] in self.jobs:
            return
        self.hide(restore=False)
        self.notification.close()
        self.toast_anchor = None
        self.target = target
        if not self.owns_target():
            self.target = None
            return
        stored = self.layouts.get(target["id"], {})
        self.layout = {}
        if isinstance(stored, dict):
            if stored.get("pinned") is True:
                self.layout["pinned"] = True
            for key in ("position", "size"):
                pair = stored.get(key)
                if (isinstance(pair, list) and len(pair) == 2
                        and all(type(value) is int and -100_000 <= value <= 100_000 for value in pair)
                        and (key == "position" or (pair[0] >= self.MIN_WIDTH and pair[1] >= self.MIN_HEIGHT))):
                    self.layout[key] = pair
        self.update_pin()
        rgba = base64.b64decode(target.get("emojiPreview", ""))
        target["emojiPixels"] = rgba if len(rgba) == EMOJI_SIZE * EMOJI_SIZE * 4 else b""
        self.emoji_image = None
        glyph = target.get("emoji", "")
        if target["emojiPixels"]:
            ppm = f"P6\n{EMOJI_SIZE} {EMOJI_SIZE}\n255\n".encode() + emoji_rgb(rgba, bytes.fromhex(COMPOSER_BACKGROUND))
            self.emoji_image = tk.PhotoImage(data=ppm, format="PPM")
        if glyph or self.emoji_image:
            self.emoji_label.configure(image=self.emoji_image or "", text="" if self.emoji_image else glyph)
            self.emoji_label.pack(side="left", before=self.title, padx=(0, 6))
        else:
            self.emoji_label.pack_forget()
        self.wrap_heading(self.layout.get("size", [self.WIDTH])[0])
        self.title.configure(text=" · ".join(filter(None, (target["alias"], target["title"]))))
        self.hint.configure(text=("Enter to send   ·   Shift+Enter for a new line   ·   Esc to close"
                                 if target["english"] else "Enter 发送　·　Shift+Enter 换行　·　Esc 收起"))
        self.text.delete("1.0", "end")
        identifier = target["id"]
        if identifier not in self.unsaved_drafts:
            try:
                saved = self.history.draft(identifier)
                if saved[0]:
                    self.drafts[identifier] = saved
                else:
                    self.drafts.pop(identifier, None)
            except (OSError, sqlite3.Error):
                self.hint.configure(text="Draft unavailable" if target["english"] else "读取草稿失败")
        draft, caret = self.drafts.get(identifier, ("", "1.0"))
        self.text.insert("1.0", draft)
        self.text.mark_set("insert", caret if re.fullmatch(r"\d+\.\d+", caret) else "end-1c")
        self.text.edit_reset()
        quote = target.get("quote")
        if quote and draft != quote:
            # A quote never replaces an existing draft and never presses Enter.
            self.text.insert("end-1c", ("\n" if draft else "") + quote)
            self.text.mark_set("insert", "end-1c")
            self.text.edit_separator()
        self.text.configure(height=2)
        self.root.geometry(f"{self.WIDTH}x{self.root.winfo_reqheight()}")
        self.root.deiconify()
        user = ctypes.windll.user32
        user.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
        user.GetAncestor.restype = wintypes.HWND
        self.wrapper = user.GetAncestor(self.root.winfo_id(), 2)
        self.desktop.set_property(self.wrapper, COMPOSER_TARGET_PROPERTY, target["hwnd"])
        self.desktop.set_property(target["hwnd"], COMPOSER_SELECTED_PROPERTY, self.wrapper)
        self.attachments.refresh()
        self.resize()
        self.root.lift()
        self.text.focus_force()
        self.pointer = None if target.get("rowBounds") else self.root.winfo_pointerxy()
        self.track_pointer()

    def resize(self):
        if not self.target or not self.wrapper or self.gesture:
            return
        if "size" in self.layout:
            width, height = self.layout["size"]
            if self.attachments.paths:
                height = max(height, self.MIN_HEIGHT + 65)
        else:
            self.root.update_idletasks()
            count = self.text.tk.call(self.text._w, "count", "-update", "-displaylines", "1.0", "end-1c")
            self.text.configure(height=max(2, min(12, int(count or 0) + 1)))
            self.root.update_idletasks()
            width, height = self.WIDTH, self.root.winfo_reqheight()
        if "position" in self.layout:
            x, y = self.layout["position"]
        else:
            x, y, *below = self.target["anchor"]
            x, y = visible_position(x, y, width, height, *below)
        self.apply_geometry(x, y, width, height)
        self.text.see("insert")

    def wrap_heading(self, width):
        reserved = 30 + self.pin_button.winfo_reqwidth() + 6
        if self.target.get("emoji") or self.emoji_image:
            reserved += self.emoji_label.winfo_reqwidth() + 6
        self.title.configure(wraplength=max(160, width - reserved))

    def apply_geometry(self, x, y, width, height, point=None):
        area = monitor_work_area(*(point or (x, y)))
        if area:
            width = min(width, area.right - area.left)
            height = min(height, area.bottom - area.top)
            x = max(area.left, min(x, area.right - width))
            y = max(area.top, min(y, area.bottom - height))
        self.wrap_heading(width)
        self.hint.configure(wraplength=max(160, width - 56))
        # The explicit plus signs keep negative monitor coordinates absolute.
        self.root.geometry(f"{width}x{height}+{x}+{y}")
        return x, y, width, height

    def begin_gesture(self, event, kind):
        if not self.target or self.busy:
            return "break"
        self.on_enter(None)
        widget = event.widget
        widget.grab_set()
        self.gesture = (kind, widget, event.x_root, event.y_root, self.root.winfo_rootx(), self.root.winfo_rooty(),
                        self.root.winfo_width(), self.root.winfo_height())
        return "break"

    def move_gesture(self, event):
        if not self.gesture:
            return "break"
        kind, _, start_x, start_y, x, y, width, height = self.gesture
        dx, dy = event.x_root - start_x, event.y_root - start_y
        if kind == "position":
            x += dx
            y += dy
            point = (event.x_root, event.y_root)
        else:
            width = max(self.MIN_WIDTH, width + dx)
            height = max(self.MIN_HEIGHT, height + dy)
            point = (x, y)
            area = monitor_work_area(*point)
            if area:
                width = min(width, max(self.MIN_WIDTH, area.right - x))
                height = min(height, max(self.MIN_HEIGHT, area.bottom - y))
        x, y, width, height = self.apply_geometry(x, y, width, height, point)
        self.layout["position"] = [x, y]
        if kind == "size":
            self.layout["size"] = [max(self.MIN_WIDTH, width), max(self.MIN_HEIGHT, height)]
        return "break"

    def end_gesture(self, _=None):
        if self.gesture:
            self.gesture[1].grab_release()
            self.gesture = None
            self.pointer = self.root.winfo_pointerxy()
            self.save_layout()
        return "break"

    def reset_size(self, _):
        self.end_gesture()
        self.layout.pop("size", None)
        self.save_layout()
        self.root.geometry(f"{self.WIDTH}x{self.root.winfo_height()}")
        self.resize()
        return "break"

    def text_changed(self, _):
        if self.text.edit_modified():
            self.text.edit_modified(False)
            self.attachments.schedule()
            self.root.after_idle(self.resize)
            if self.target and not self.busy:
                now = time.monotonic()
                self.draft_deadline = self.draft_deadline or now + 2
                if self.draft_timer:
                    self.root.after_cancel(self.draft_timer)
                delay = max(1, min(600, round((self.draft_deadline - now) * 1000)))
                self.draft_timer = self.root.after(delay, self.persist_draft)

    def persist_draft(self, keep=True, *, already_cleared=False):
        if self.draft_timer:
            self.root.after_cancel(self.draft_timer)
        self.draft_timer = self.draft_deadline = None
        if not self.target:
            return
        identifier = self.target["id"]
        previous = self.drafts.get(identifier)
        text = self.text.get("1.0", "end-1c") if keep else ""
        current = (text, self.text.index("insert")) if text else None
        if current == previous and identifier not in self.unsaved_drafts:
            return
        if current:
            self.drafts[identifier] = current
        else:
            self.drafts.pop(identifier, None)
        try:
            if not already_cleared:
                self.history.save_draft(identifier, text, current[1] if current else "1.0")
            self.unsaved_drafts.discard(identifier)
        except (OSError, sqlite3.Error):
            # Keep the in-memory copy and try again when the editor is dismissed.
            self.unsaved_drafts.add(identifier)
            self.toast("Draft storage unavailable.", "草稿保存失败，请检查本地存储。", tone="warning")
        if bool(previous) != bool(current) and sys.stdout:
            try:
                print(json.dumps({"id": identifier, "draft": bool(current)}), flush=True)
            except OSError:
                pass

    def paste(self, _):
        paths = clipboard_file_paths()
        if not paths:
            try:
                screenshot = save_clipboard_screenshot(self.workspace)
            except OSError:
                self.hint.configure(text=("Could not save the clipboard image. Try pasting again."
                                          if self.target["english"] else "无法保存剪贴板里的截图，请重新粘贴。"))
                return "break"
            if screenshot is None:
                return None
            paths = [screenshot]
        value = " ".join(f'"{path}"' if any(char.isspace() for char in path) else path for path in paths)
        if self.text.tag_ranges("sel"):
            self.text.delete("sel.first", "sel.last")
        # Keep consecutive file pastes distinct, including paths without quotes.
        if self.text.get("insert-1c", "insert").strip():
            value = " " + value
        if self.text.get("insert", "insert+1c").strip():
            value += " "
        self.text.insert("insert", value)
        return "break"

    def record_submission(self, status):
        if not self.submission:
            return False
        body, self.submission = self.submission, None
        try:
            mid = self.history.record(self.target, body, status)
        except (OSError, sqlite3.Error, ValueError):
            self.toast("History unavailable. Check WT before retrying.",
                       "历史记录保存失败，请先检查终端再决定是否重发。", tone="warning")
            return False
        if sys.stdout:
            try:
                event = {"id": self.target["id"], "history": True}
                if self.target.get("hwnd"):
                    event.update(hwnd=self.target["hwnd"], message=mid, status=status,
                                 started=self.submission_started)
                print(json.dumps(event), flush=True)
            except OSError:
                pass
        return True

    def hide(self, restore=True, keep=True, *, already_cleared=False):
        self.record_submission("uncertain")
        self.pin_hint.place_forget()
        if self.pointer_timer:
            self.root.after_cancel(self.pointer_timer)
            self.pointer_timer = None
        self.attachments.clear()
        self.end_gesture()
        if self.pending_submit is not None:
            self.root.after_cancel(self.pending_submit)
            self.pending_submit = None
        self.busy = False
        if self.dismiss is not None:
            self.root.after_cancel(self.dismiss)
            self.dismiss = None
        if self.target:
            self.persist_draft(keep, already_cleared=already_cleared)
            if restore:
                self.focus_target()
        if self.wrapper:
            remove = ctypes.windll.user32.RemovePropW
            remove.argtypes = (wintypes.HWND, wintypes.LPCWSTR)
            remove.restype = wintypes.HANDLE
            if self.target:
                hwnd = self.target["hwnd"]
                if self.desktop.get_property(hwnd, COMPOSER_SELECTED_PROPERTY) == self.wrapper:
                    remove(hwnd, COMPOSER_SELECTED_PROPERTY)
            remove(self.wrapper, COMPOSER_TARGET_PROPERTY)
            self.wrapper = None
        self.root.withdraw()
        self.target = None

    def toast(self, english, chinese, timeout=0, tone="sending", *, target=None, anchor=None):
        target = target or self.target
        anchor = anchor or self.toast_anchor
        message = english if target["english"] else chinese
        emoji = target.get("emojiPixels", b"")
        if not emoji and target.get("emoji"):
            message = f"{target['emoji']} {message}"
        width, height = max(205, len(message) * (8 if target["english"] else 16) + 76), 54
        if emoji:
            width += EMOJI_SIZE + 2
        if tone == "warning":
            width += 40
        if anchor:
            left, top, editor_width, editor_height = anchor
            area = monitor_work_area(left + editor_width // 2, top + editor_height // 2)
            if area:
                width = min(width, area.right - area.left)
            x, y = notification_position(anchor, width, height)
        else:
            x, y, *below = target["anchor"]
            x, y = visible_position(x, y, width, height, *below)
        notifications = self.delivery_warnings if tone == "warning" and target is not self.target else self.notification
        window = notifications.show(message, tone, x, y, width, height, emoji)
        if window and timeout and tone != "warning":
            def dismiss():
                if self.notification.handle == window:
                    self.notification.close()
            self.root.after(timeout, dismiss)
        return window

    def on_enter(self, _):
        if self.dismiss is not None:
            self.root.after_cancel(self.dismiss)
            self.dismiss = None

    def pointer_inside(self):
        x, y = self.root.winfo_pointerxy()
        bounds = self.target.get("rowBounds")
        if bounds and bounds[0] <= x < bounds[2] and bounds[1] <= y < bounds[3]:
            return True
        left, top = self.root.winfo_rootx(), self.root.winfo_rooty()
        return (left - 12 <= x <= left + self.root.winfo_width() + 12
                and top - 12 <= y <= top + self.root.winfo_height() + 12)

    def should_dismiss(self):
        return (self.target and not self.layout.get("pinned") and not self.busy
                and not self.gesture and not self.attachments.viewer and not self.pointer_inside())

    def on_leave(self, _):
        if not self.should_dismiss():
            self.on_enter(None)
        elif self.dismiss is None:
            self.dismiss = self.root.after(300, self.dismiss_if_outside)

    def dismiss_if_outside(self):
        self.dismiss = None
        if self.should_dismiss():
            self.hide(restore=self.desktop.active_window() == self.wrapper)

    def fail(self, english, chinese):
        self.root.deiconify()
        self.root.lift()
        self.text.focus_force()
        self.hint.configure(text=english if self.target["english"] else chinese)
        self.busy = False

    def background(self):
        return self.target and self.target.get("deliveryToken")

    def submit_background(self, text):
        target = self.target
        identifier = target["id"]
        if identifier in self.unsaved_drafts:
            self.busy = False
            return
        job = uuid.uuid4().hex
        event = {"id": identifier, "send": True, "job": job, "token": target["deliveryToken"],
                 "revision": self.history.revision(text)}
        self.hide(restore=False)
        window = self.toast("Sending in background…", "正在后台发送…", target=target)
        self.jobs[identifier] = (job, target, self.toast_anchor, window)
        try:
            print(json.dumps(event), file=sys.stdout, flush=True)
        except (OSError, ValueError):
            self.delivery_result(event)
            return
        self.root.after(15000, self.delivery_result, event)

    def delivery_result(self, event):
        identifier = event["id"]
        pending = self.jobs.get(identifier)
        if not pending or pending[0] != event["job"]:
            return
        _, target, anchor, window = self.jobs.pop(identifier)
        latest = window and self.notification.handle == window
        if latest:
            self.notification.close()
        if event.get("status") == "sent":
            self.drafts.pop(identifier, None)
            if latest:
                self.toast("Submit key sent", "已发送提交键", 1400, "sent", target=target, anchor=anchor)
            return
        name = (target.get("alias") or target["title"])[:24]
        if event.get("status") == "failed":
            english, chinese = "Not sent. Check Agent. Draft kept.", "未发送，请检查 Agent。已保留草稿。"
        else:
            english, chinese = "Unconfirmed. Check WT before retrying.", "提交未确认，请先检查终端，避免重复发送。"
        if self.target:
            # Don't cover the editor of a new conversation with an earlier failure.
            anchor = (anchor[0], self.root.winfo_rooty() + self.root.winfo_height() + 8, anchor[2], 54)
        self.toast(name + " · " + english, name + " · " + chinese, tone="warning", target=target, anchor=anchor)

    def submit(self, _):
        if not self.target:
            return "break"
        text = self.text.get("1.0", "end-1c")
        if self.busy or self.attachments.viewer or not text.strip():
            return "break"
        if not valid_submission(text):
            self.fail("Use up to 4,000 printable characters.", "请输入最多 4000 字，支持换行。")
            return "break"
        self.persist_draft()
        self.busy = True
        self.on_enter(None)
        self.toast_anchor = (self.root.winfo_rootx(), self.root.winfo_rooty(),
                             self.root.winfo_width(), self.root.winfo_height())
        if self.background():
            self.submit_background(text)
            return "break"
        self.submission = text
        self.submission_started = time.time_ns() // 1_000_000
        hwnd = self.target["hwnd"]
        self.focus_target()
        self.root.withdraw()
        self.toast("Sending to terminal…", "正在发送到终端…")
        self.pending_submit = self.root.after(40, self.deliver_to_terminal, hwnd, text)
        return "break"

    def deliver_to_terminal(self, hwnd, text):
        self.pending_submit = None
        delivered = self.checked_paste(hwnd, text)
        if not delivered:
            if delivered is None:
                self.toast("Text not sent. Draft kept.", "文字尚未送出，草稿已保留。", tone="warning")
                self.record_submission("failed")
            else:
                self.toast("Text may be in WT. Check before retrying.",
                           "文字可能已在 WT，请检查后再重试。", tone="warning")
            self.hide(restore=False)
            return
        # Allow the TUI to finish processing the paste before pressing Enter.
        self.pending_submit = self.root.after(650, self.submit_to_terminal, hwnd)

    def submit_to_terminal(self, hwnd):
        self.pending_submit = None
        if not self.checked_enter(hwnd):
            self.toast("Text may be in WT. Submission unconfirmed.",
                       "文字可能已在 WT，提交未确认，请检查终端。", tone="warning")
            self.hide(restore=False)
            return
        self.toast("Submit key sent", "已发送提交键", 1400, "sent")
        cleared = self.record_submission("sent")
        self.hide(restore=False, keep=False, already_cleared=cleared)


if __name__ == "__main__":
    ctypes.windll.ole32.OleInitialize(None)
    try:
        root = tk.Tk()
        root.withdraw()
        if sys.argv[1:] == ["--inline"]:
            submission = json.load(sys.stdin.buffer)
            status = TerminalDelivery(root, submission).deliver(submission["text"])
            print(status, flush=True)
        else:
            Composer(root, Path(sys.argv[1]) if len(sys.argv) > 1 else None)
            root.mainloop()
    finally:
        ctypes.windll.ole32.OleUninitialize()
