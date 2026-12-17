"""Non-activating Windows notifications for the terminal composer."""

import ctypes
from ctypes import wintypes
from struct import pack


def color(hex_value):
    return int.from_bytes(bytes.fromhex(hex_value), "little")


EMOJI_SIZE = 40
COMPOSER_BACKGROUND = "a7c6ef"
COMPOSER_BORDER = "24579c"
COMPOSER_TEXT = "142f58"


def emoji_rgb(rgba, background, bgr=False):
    result = bytearray()
    order = (2, 1, 0) if bgr else (0, 1, 2)
    for index in range(0, len(rgba), 4):
        opacity = rgba[index + 3]
        result.extend((rgba[index + channel] * opacity + background[channel] * (255 - opacity) + 127) // 255
                      for channel in order)
    return bytes(result)


class Paint(ctypes.Structure):
    _fields_ = [("dc", wintypes.HDC), ("erase", wintypes.BOOL), ("area", wintypes.RECT),
                ("restore", wintypes.BOOL), ("update", wintypes.BOOL), ("reserved", ctypes.c_byte * 32)]


WindowProc = ctypes.WINFUNCTYPE(wintypes.LPARAM, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class WindowClass(ctypes.Structure):
    _fields_ = [("style", wintypes.UINT), ("proc", WindowProc), ("cls_extra", ctypes.c_int),
                ("wnd_extra", ctypes.c_int), ("instance", wintypes.HINSTANCE), ("icon", wintypes.HICON),
                ("cursor", wintypes.HANDLE), ("brush", wintypes.HBRUSH), ("menu", wintypes.LPCWSTR),
                ("name", wintypes.LPCWSTR)]


def bind(dll, name, result, *types):
    function = getattr(dll, name)
    function.restype, function.argtypes = result, types
    return function


class TerminalToast:
    CLASS = "ProxyDeskTerminalToast"

    def __init__(self, window_class=CLASS):
        self.window_class = window_class
        user = ctypes.windll.user32
        gdi = ctypes.windll.gdi32
        kernel = ctypes.windll.kernel32
        hwnd, dc, handle = wintypes.HWND, wintypes.HDC, wintypes.HANDLE
        integer, rect = ctypes.c_int, ctypes.POINTER(wintypes.RECT)
        self.close_window = bind(user, "DestroyWindow", wintypes.BOOL, hwnd)
        self.open_window = bind(user, "CreateWindowExW", hwnd, wintypes.DWORD, wintypes.LPCWSTR,
                                wintypes.LPCWSTR, wintypes.DWORD, integer, integer, integer, integer,
                                hwnd, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID)
        self.show_window = bind(user, "ShowWindowAsync", wintypes.BOOL, hwnd, integer)
        self.default = bind(user, "DefWindowProcW", wintypes.LPARAM, hwnd, wintypes.UINT,
                            wintypes.WPARAM, wintypes.LPARAM)
        self.begin = bind(user, "BeginPaint", dc, hwnd, ctypes.POINTER(Paint))
        self.end = bind(user, "EndPaint", wintypes.BOOL, hwnd, ctypes.POINTER(Paint))
        self.client = bind(user, "GetClientRect", wintypes.BOOL, hwnd, rect)
        self.screen_to_client = bind(user, "ScreenToClient", wintypes.BOOL, hwnd, ctypes.POINTER(wintypes.POINT))
        self.fill = bind(user, "FillRect", integer, dc, rect, wintypes.HBRUSH)
        self.draw_text = bind(user, "DrawTextW", integer, dc, wintypes.LPCWSTR, integer, rect, wintypes.UINT)
        self.region = bind(gdi, "CreateRoundRectRgn", handle, integer, integer, integer, integer, integer, integer)
        self.set_region = bind(user, "SetWindowRgn", integer, hwnd, handle, wintypes.BOOL)
        self.brush = bind(gdi, "CreateSolidBrush", wintypes.HBRUSH, wintypes.DWORD)
        self.delete = bind(gdi, "DeleteObject", wintypes.BOOL, handle)
        self.select = bind(gdi, "SelectObject", handle, dc, handle)
        self.text_color = bind(gdi, "SetTextColor", wintypes.DWORD, dc, wintypes.DWORD)
        self.back_mode = bind(gdi, "SetBkMode", integer, dc, integer)
        self.stock = bind(gdi, "GetStockObject", handle, integer)
        self.draw_bitmap = bind(gdi, "StretchDIBits", integer, dc, *([integer] * 8),
                                ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT, wintypes.DWORD)
        make_font = bind(gdi, "CreateFontW", handle, *([integer] * 5), *([wintypes.DWORD] * 8), wintypes.LPCWSTR)
        self.font = make_font(-16, 0, 0, 0, 600, 0, 0, 0, 1, 0, 0, 5, 0, "Microsoft YaHei UI")
        self.handle = None
        self.emoji = b""
        self.windows = {}
        self.proc = WindowProc(self.paint_window)
        self.instance = bind(kernel, "GetModuleHandleW", wintypes.HMODULE, wintypes.LPCWSTR)(None)
        register = bind(user, "RegisterClassW", wintypes.ATOM, ctypes.POINTER(WindowClass))
        register(ctypes.byref(WindowClass(0, self.proc, 0, 0, self.instance, None, None, None, None, self.window_class)))

    def show(self, message, tone, x, y, width, height, emoji=b"", on_click=None):
        self.close()
        self.emoji = emoji_rgb(emoji, bytes.fromhex(COMPOSER_BACKGROUND), bgr=True) if emoji else b""
        warning = tone == "warning"
        style = 0x08000088 if warning or on_click else 0x080000A8
        window = self.open_window(style, self.window_class, message, 0x80000000, x, y, width, height,
                                  None, None, self.instance, None)
        if window:
            self.windows[window] = (message, tone, self.emoji, on_click)
            if not warning:
                self.handle = window
            region = self.region(0, 0, width + 1, height + 1, 18, 18)
            if region and not self.set_region(window, region, True):
                self.delete(region)
            self.show_window(window, 4)
        return window

    def close(self, window=None):
        window = window or self.handle
        if window:
            self.windows.pop(window, None)
            self.close_window(window)
            if window == self.handle:
                self.handle = None

    def close_all(self):
        for window in list(self.windows):
            self.close(window)

    def close_rect(self, area):
        return wintypes.RECT(area.right - 42, 12, area.right - 12, area.bottom - 12)

    def over_close(self, hwnd, point):
        area = wintypes.RECT()
        self.client(hwnd, ctypes.byref(area))
        close = self.close_rect(area)
        return close.left <= point.x < close.right and close.top <= point.y < close.bottom

    def paint_window(self, hwnd, message, word, data):
        content = self.windows.get(hwnd)
        if message == 0x0082:  # WM_NCDESTROY
            self.windows.pop(hwnd, None)
            if self.handle == hwnd:
                self.handle = None
        if content and content[1] == "warning":
            if message == 0x0021:  # WM_MOUSEACTIVATE
                return 3  # MA_NOACTIVATE
            if message in (0x0084, 0x0202):  # WM_NCHITTEST, WM_LBUTTONUP
                point = wintypes.POINT(ctypes.c_int16(data).value, ctypes.c_int16(data >> 16).value)
                if message == 0x0084:
                    self.screen_to_client(hwnd, ctypes.byref(point))
                    return 1 if self.over_close(hwnd, point) else -1
                if self.over_close(hwnd, point):
                    self.close(hwnd)
                return 0
        if content and content[3]:
            if message == 0x0021:
                return 3  # MA_NOACTIVATE
            if message == 0x0202:  # WM_LBUTTONUP
                self.close(hwnd)
                content[3]()
                return 0
        if message == 0x0014:  # WM_ERASEBKGND
            return 1
        if message != 0x000F or not content:  # WM_PAINT
            return self.default(hwnd, message, word, data)
        label, tone, image, _ = content
        paint, area = Paint(), wintypes.RECT()
        dc = self.begin(hwnd, ctypes.byref(paint))
        try:
            self.client(hwnd, ctypes.byref(area))
            accent, badge, symbol = {
                "sending": ("2254ad", "dceaff", "↗"),
                "sent": ("2053a5", "dceaff", "✓"),
                "warning": ("975014", "ffedcf", "!"),
                "reply": ("12604e", "daf5e9", "✓"),
            }[tone]
            inset = EMOJI_SIZE + 2 if image else 0
            for coords, fill in [
                ((0, 0, area.right, area.bottom), COMPOSER_BORDER),
                ((1, 1, area.right - 1, area.bottom - 1), COMPOSER_BACKGROUND),
                ((12 + inset, 12, 42 + inset, area.bottom - 12), badge),
            ]:
                brush = self.brush(color(fill))
                self.fill(dc, ctypes.byref(wintypes.RECT(*coords)), brush)
                self.delete(brush)
            if image:
                header = pack("<IiiHHIIiiII", 40, EMOJI_SIZE, -EMOJI_SIZE, 1, 24, 0,
                              len(image), 0, 0, 0, 0)
                self.draw_bitmap(dc, 8, (area.bottom - EMOJI_SIZE) // 2, EMOJI_SIZE, EMOJI_SIZE,
                                 0, 0, EMOJI_SIZE, EMOJI_SIZE, image, header, 0, 0x00cc0020)
            old_font = self.select(dc, self.font or self.stock(17))
            self.back_mode(dc, 1)
            self.text_color(dc, color(accent))
            self.draw_text(dc, symbol, -1, ctypes.byref(wintypes.RECT(12 + inset, 0, 42 + inset, area.bottom)), 0x825)
            self.text_color(dc, color(COMPOSER_TEXT))
            text_right = area.right - 12
            if tone == "warning":
                close = self.close_rect(area)
                brush = self.brush(color("dceaff"))
                self.fill(dc, ctypes.byref(close), brush)
                self.delete(brush)
                self.draw_text(dc, "×", -1, ctypes.byref(close), 0x825)
                text_right = close.left - 8
            self.draw_text(dc, label, -1, ctypes.byref(wintypes.RECT(53 + inset, 0, text_right, area.bottom)), 0x8824)
            self.select(dc, old_font)
        finally:
            self.end(hwnd, ctypes.byref(paint))
        return 0
