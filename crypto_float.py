"""Always-on-top window for selected USDT crypto prices."""

from __future__ import annotations

import json
import socket
import sys
import threading
import urllib.error
import urllib.request
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import tkinter as tk

INTERVAL_SECONDS = 5
LOCK_PORT = 47621
APP_DIR = (
    Path.home() / "Library" / "Application Support" / "CryptoFloat"
    if sys.platform == "darwin"
    else Path.home() / "AppData" / "Roaming" / "CryptoFloat"
    if sys.platform == "win32"
    else Path.home() / ".config" / "CryptoFloat"
)
STATE_PATH = APP_DIR / "window.json"
OLD_STATE_PATH = Path.home() / "AppData" / "Roaming" / "BtcFloat" / "window.json"
TICKER_URL = "https://www.okx.com/api/v5/market/ticker?instId={inst_id}"

BG = "#1c1c1c"
INK = "#f3f3f3"
MUTED = "#8d8d8d"
UP = "#e15b4c"
DOWN = "#2f9d6a"
FLAT = "#b0b0b0"
FAMILY = "Microsoft YaHei UI"


def hold_single_instance() -> socket.socket | None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", LOCK_PORT))
    except OSError:
        sock.close()
        return None
    sock.listen(1)
    return sock


def normalize_symbol(text: str) -> str:
    symbol = text.strip().upper().replace(" ", "")
    if symbol.endswith("-USDT"):
        symbol = symbol[:-5]
    elif symbol.endswith("USDT") and len(symbol) > 4:
        symbol = symbol[:-4]
    if not symbol.isascii() or not symbol.isalnum() or len(symbol) > 20:
        raise ValueError("请输入币种代码，例如 ETH。")
    return symbol


def inst_id(symbol: str) -> str:
    return f"{symbol}-USDT"


def fetch_quotes(symbols: list[str]) -> list[tuple[str, Decimal | None, Decimal | None]]:
    if not symbols:
        return []
    quotes = [_quote_for(symbol) for symbol in symbols]
    if all(last is None for _symbol, last, _change in quotes):
        raise urllib.error.URLError("行情暂时不可用。")
    return quotes


def _quote_for(symbol: str) -> tuple[str, Decimal | None, Decimal | None]:
    try:
        row = _one_ticker(symbol)
    except (urllib.error.URLError, OSError, KeyError, ValueError, json.JSONDecodeError):
        row = None
    return _quote_from_row(symbol, row)


def symbol_exists(symbol: str) -> bool:
    row = _one_ticker(symbol)
    return row is not None and row.get("last") not in (None, "")


def _one_ticker(symbol: str) -> dict | None:
    payload = _get_json(TICKER_URL.format(inst_id=inst_id(symbol)))
    if payload.get("code") != "0" or not payload.get("data"):
        return None
    return payload["data"][0]


def _quote_from_row(symbol: str, row: dict | None) -> tuple[str, Decimal | None, Decimal | None]:
    if not row or row.get("last") in (None, ""):
        return symbol, None, None
    last = Decimal(row["last"])
    opened = Decimal(row.get("sodUtc8") or "0")
    change = None if opened == 0 else (last - opened) / opened * Decimal(100)
    return symbol, last, change


def _get_json(url: str) -> dict:
    request = urllib.request.Request(url, headers={"User-Agent": "CryptoFloat/1.0"})
    with urllib.request.urlopen(request, timeout=8) as response:
        return json.loads(response.read().decode("utf-8"))


def format_price(value: Decimal) -> str:
    abs_value = abs(value)
    if abs_value >= 1:
        amount = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return f"{amount:,.2f}"
    places = Decimal("0.000001") if abs_value >= Decimal("0.0001") else Decimal("0.00000001")
    text = f"{value.quantize(places, rounding=ROUND_HALF_UP):f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def format_change(value: Decimal | None) -> tuple[str, str]:
    if value is None:
        return "--", FLAT
    amount = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if amount > 0:
        return f"+{amount}%", UP
    if amount < 0:
        return f"{amount}%", DOWN
    return "0.00%", FLAT


def load_state() -> dict:
    data = _read_json(STATE_PATH)
    if not data and OLD_STATE_PATH.exists():
        data = _read_json(OLD_STATE_PATH)
    symbols = ["BTC"] if "symbols" not in data else _clean_symbols(data.get("symbols"))
    return {"x": _int_or_none(data.get("x")), "y": _int_or_none(data.get("y")), "symbols": symbols}


def _clean_symbols(value) -> list[str]:
    if not isinstance(value, list):
        return ["BTC"]
    symbols = []
    for item in value:
        try:
            symbol = normalize_symbol(str(item))
        except ValueError:
            continue
        if symbol not in symbols:
            symbols.append(symbol)
    return symbols


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _int_or_none(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


BACKGROUND_ALPHA = 128


def _argb(color: str, alpha: int) -> int:
    value = color.lstrip("#")
    if len(value) != 6:
        value = "f3f3f3"
    red = int(value[0:2], 16)
    green = int(value[2:4], 16)
    blue = int(value[4:6], 16)
    return (alpha << 24) | (red << 16) | (green << 8) | blue


def present_layered_text(hwnd: int, width: int, height: int, labels: list[tuple]) -> None:
    """Draw solid text over a 90% transparent background. Windows only."""
    if width < 2 or height < 2 or sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    gdiplus = ctypes.windll.gdiplus
    _start_gdiplus(gdiplus)

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", ctypes.c_long),
            ("biHeight", ctypes.c_long),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", ctypes.c_long),
            ("biYPelsPerMeter", ctypes.c_long),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    class POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

    class SIZE(ctypes.Structure):
        _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]

    class BLENDFUNCTION(ctypes.Structure):
        _fields_ = [
            ("BlendOp", ctypes.c_byte),
            ("BlendFlags", ctypes.c_byte),
            ("SourceConstantAlpha", ctypes.c_byte),
            ("AlphaFormat", ctypes.c_byte),
        ]

    class RectF(ctypes.Structure):
        _fields_ = [
            ("X", ctypes.c_float),
            ("Y", ctypes.c_float),
            ("Width", ctypes.c_float),
            ("Height", ctypes.c_float),
        ]

    user32.GetDC.restype = wintypes.HDC
    user32.GetDC.argtypes = [wintypes.HWND]
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    gdi32.CreateDIBSection.restype = wintypes.HBITMAP
    gdi32.CreateDIBSection.argtypes = [
        wintypes.HDC,
        ctypes.c_void_p,
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p),
        wintypes.HANDLE,
        wintypes.DWORD,
    ]
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    header = BITMAPINFOHEADER()
    header.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    header.biWidth = width
    header.biHeight = -height
    header.biPlanes = 1
    header.biBitCount = 32
    header.biCompression = 0
    bits = ctypes.c_void_p()
    screen = user32.GetDC(0)
    bitmap = gdi32.CreateDIBSection(screen, ctypes.byref(header), 0, ctypes.byref(bits), None, 0)
    if not bitmap:
        user32.ReleaseDC(0, screen)
        raise OSError("无法创建浮窗画面。")
    image = graphics = fill = None
    try:
        image = _gdi_bitmap(gdiplus, width, height, bits)
        graphics = _gdi_graphics(gdiplus, image)
        fill = _solid(gdiplus, _argb(BG, BACKGROUND_ALPHA))
        _check(gdiplus.GdipFillRectangleI(graphics, fill, 0, 0, width, height), "fill")
        _delete(gdiplus, "GdipDeleteBrush", fill)
        fill = None
        for left, top, box_width, box_height, text, color, font_name, size, bold, anchor in labels:
            if not text:
                continue
            _draw_text(
                gdiplus,
                graphics,
                text,
                left,
                top,
                box_width,
                box_height,
                color,
                font_name,
                size,
                bold,
                anchor,
                RectF,
            )
        _delete(gdiplus, "GdipDeleteGraphics", graphics)
        graphics = None
        _delete(gdiplus, "GdipDisposeImage", image)
        image = None
        _update_layered(user32, gdi32, hwnd, screen, bitmap, width, height, POINT, SIZE, BLENDFUNCTION)
    finally:
        if fill:
            _delete(gdiplus, "GdipDeleteBrush", fill)
        if graphics:
            _delete(gdiplus, "GdipDeleteGraphics", graphics)
        if image:
            _delete(gdiplus, "GdipDisposeImage", image)
        gdi32.DeleteObject(bitmap)
        user32.ReleaseDC(0, screen)


_GDIPLUS_TOKEN = None


def _start_gdiplus(gdiplus) -> None:
    global _GDIPLUS_TOKEN
    if _GDIPLUS_TOKEN is not None:
        return
    import ctypes

    class GdiplusStartupInput(ctypes.Structure):
        _fields_ = [
            ("GdiplusVersion", ctypes.c_uint32),
            ("DebugEventCallback", ctypes.c_void_p),
            ("SuppressBackgroundThread", ctypes.c_int),
            ("SuppressExternalCodecs", ctypes.c_int),
        ]

    token = ctypes.c_ulong()
    startup = GdiplusStartupInput(1, None, 0, 0)
    gdiplus.GdiplusStartup.argtypes = [ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(GdiplusStartupInput), ctypes.c_void_p]
    gdiplus.GdiplusStartup.restype = ctypes.c_int
    _check(gdiplus.GdiplusStartup(ctypes.byref(token), ctypes.byref(startup), None), "startup")
    _GDIPLUS_TOKEN = token


def _gdi_bitmap(gdiplus, width: int, height: int, bits):
    import ctypes

    image = ctypes.c_void_p()
    gdiplus.GdipCreateBitmapFromScan0.argtypes = [
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    gdiplus.GdipCreateBitmapFromScan0.restype = ctypes.c_int
    _check(
        gdiplus.GdipCreateBitmapFromScan0(width, height, width * 4, 0x000E200B, bits, ctypes.byref(image)),
        "bitmap",
    )
    return image


def _gdi_graphics(gdiplus, image):
    import ctypes

    graphics = ctypes.c_void_p()
    gdiplus.GdipGetImageGraphicsContext.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    gdiplus.GdipGetImageGraphicsContext.restype = ctypes.c_int
    _check(gdiplus.GdipGetImageGraphicsContext(image, ctypes.byref(graphics)), "graphics")
    gdiplus.GdipSetTextRenderingHint.argtypes = [ctypes.c_void_p, ctypes.c_int]
    gdiplus.GdipSetTextRenderingHint.restype = ctypes.c_int
    gdiplus.GdipSetTextRenderingHint(graphics, 4)
    return graphics


def _solid(gdiplus, color: int):
    import ctypes

    brush = ctypes.c_void_p()
    gdiplus.GdipCreateSolidFill.argtypes = [ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)]
    gdiplus.GdipCreateSolidFill.restype = ctypes.c_int
    _check(gdiplus.GdipCreateSolidFill(color, ctypes.byref(brush)), "brush")
    return brush


def _draw_text(gdiplus, graphics, text, left, top, box_width, box_height, color, font_name, size, bold, anchor, rect_type) -> None:
    import ctypes

    family = ctypes.c_void_p()
    font = ctypes.c_void_p()
    fmt = ctypes.c_void_p()
    brush = None
    try:
        gdiplus.GdipCreateFontFamilyFromName.argtypes = [ctypes.c_wchar_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        gdiplus.GdipCreateFontFamilyFromName.restype = ctypes.c_int
        if gdiplus.GdipCreateFontFamilyFromName(font_name, None, ctypes.byref(family)) != 0:
            _check(gdiplus.GdipCreateFontFamilyFromName("Arial", None, ctypes.byref(family)), "family")
        gdiplus.GdipCreateFont.argtypes = [ctypes.c_void_p, ctypes.c_float, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)]
        gdiplus.GdipCreateFont.restype = ctypes.c_int
        _check(gdiplus.GdipCreateFont(family, ctypes.c_float(size), 1 if bold else 0, 2, ctypes.byref(font)), "font")
        gdiplus.GdipCreateStringFormat.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)]
        gdiplus.GdipCreateStringFormat.restype = ctypes.c_int
        _check(gdiplus.GdipCreateStringFormat(0, 0, ctypes.byref(fmt)), "format")
        gdiplus.GdipSetStringFormatAlign.argtypes = [ctypes.c_void_p, ctypes.c_int]
        gdiplus.GdipSetStringFormatAlign.restype = ctypes.c_int
        gdiplus.GdipSetStringFormatAlign(fmt, 2 if anchor == "e" else 0)
        gdiplus.GdipSetStringFormatLineAlign.argtypes = [ctypes.c_void_p, ctypes.c_int]
        gdiplus.GdipSetStringFormatLineAlign.restype = ctypes.c_int
        gdiplus.GdipSetStringFormatLineAlign(fmt, 1)
        gdiplus.GdipSetStringFormatFlags.argtypes = [ctypes.c_void_p, ctypes.c_int]
        gdiplus.GdipSetStringFormatFlags.restype = ctypes.c_int
        gdiplus.GdipSetStringFormatFlags(fmt, 0x00005000)
        brush = _solid(gdiplus, _argb(color, 255))
        rect = rect_type(float(left), float(top), float(box_width), float(box_height))
        gdiplus.GdipDrawString.argtypes = [
            ctypes.c_void_p,
            ctypes.c_wchar_p,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.POINTER(rect_type),
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        gdiplus.GdipDrawString.restype = ctypes.c_int
        _check(gdiplus.GdipDrawString(graphics, text, -1, font, ctypes.byref(rect), fmt, brush), "text")
    finally:
        if brush:
            _delete(gdiplus, "GdipDeleteBrush", brush)
        _delete(gdiplus, "GdipDeleteStringFormat", fmt)
        _delete(gdiplus, "GdipDeleteFont", font)
        _delete(gdiplus, "GdipDeleteFontFamily", family)


def _update_layered(user32, gdi32, hwnd: int, screen, bitmap, width: int, height: int, point_type, size_type, blend_type) -> None:
    import ctypes
    from ctypes import wintypes

    user32.GetDC.restype = wintypes.HDC
    user32.GetDC.argtypes = [wintypes.HWND]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.CreateDIBSection.restype = wintypes.HBITMAP
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    memory = gdi32.CreateCompatibleDC(screen)
    previous = gdi32.SelectObject(memory, bitmap)
    target = wintypes.HWND(hwnd)
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        get_long = user32.GetWindowLongPtrW
        set_long = user32.SetWindowLongPtrW
    else:
        get_long = user32.GetWindowLongW
        set_long = user32.SetWindowLongW
    get_long.restype = ctypes.c_size_t
    get_long.argtypes = [wintypes.HWND, ctypes.c_int]
    set_long.restype = ctypes.c_size_t
    set_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_size_t]
    style = get_long(target, -20)
    set_long(target, -20, style | 0x00080000)
    origin = point_type(0, 0)
    size = size_type(width, height)
    blend = blend_type(0, 0, 255, 1)
    user32.UpdateLayeredWindow.restype = wintypes.BOOL
    user32.UpdateLayeredWindow.argtypes = [
        wintypes.HWND,
        wintypes.HDC,
        ctypes.POINTER(point_type),
        ctypes.POINTER(size_type),
        wintypes.HDC,
        ctypes.POINTER(point_type),
        wintypes.DWORD,
        ctypes.POINTER(blend_type),
        wintypes.DWORD,
    ]
    updated = user32.UpdateLayeredWindow(target, None, None, ctypes.byref(size), memory, ctypes.byref(origin), 0, ctypes.byref(blend), 2)
    gdi32.SelectObject(memory, previous)
    gdi32.DeleteDC(memory)
    if not updated:
        raise OSError("无法更新浮窗画面。")


def _check(status: int, step: str) -> None:
    if status != 0:
        raise OSError(f"绘制浮窗失败：{step} {status}")


def _window_parent(hwnd: int) -> int:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    user32.GetParent.argtypes = [wintypes.HWND]
    user32.GetParent.restype = wintypes.HWND
    parent = user32.GetParent(wintypes.HWND(hwnd))
    return int(parent) if parent else 0


def _delete(gdiplus, name: str, handle) -> None:
    if not handle:
        return
    import ctypes

    function = getattr(gdiplus, name)
    function.argtypes = [ctypes.c_void_p]
    function.restype = ctypes.c_int
    function(handle)


class FloatWindow:
    def __init__(self) -> None:
        self.root = tk.Tk()
        self.root.title("CryptoFloat")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(bg=BG, highlightthickness=0)
        if sys.platform != "win32":
            self.root.attributes("-alpha", 0.1)
        state = load_state()
        self._symbols = list(state["symbols"])
        self._saved_x = state["x"]
        self._saved_y = state["y"]
        self._lock = threading.Lock()
        self._fetching = threading.Lock()
        self._stop = threading.Event()
        self._drag: tuple[int, int] | None = None
        self._settings: tk.Toplevel | None = None
        self._paint_after: str | None = None
        self._painting = False
        self._layered = False
        self.row_labels: dict[str, tuple[tk.Label, tk.Label]] = {}

        self.shell = tk.Frame(self.root, bg=BG, highlightthickness=0)
        self.shell.pack(fill="both", expand=True, padx=4, pady=4)

        self.rows_frame = tk.Frame(self.shell, bg=BG)
        self.rows_frame.pack(fill="x", padx=12, pady=(8, 10))
        self._rebuild_rows()

        menu = tk.Menu(self.root, tearoff=0)
        menu.add_command(label="立即刷新", command=self.refresh_now)
        menu.add_command(label="设置", command=self.open_settings)
        menu.add_command(label="退出", command=self.close)
        self.menu = menu
        self.root.bind("<Button-3>", self._popup)
        self.root.bind("<Escape>", lambda _event: self.close())
        self.root.bind("<Double-Button-1>", lambda _event: self.refresh_now())
        self._bind_drag(self.root)

        if sys.platform == "win32":
            self.root.bind("<Configure>", lambda _event: self._request_paint())
            self.root.bind("<Expose>", lambda _event: self._request_paint())
        self.root.update_idletasks()
        self._place()
        self._request_paint()
        self.worker = threading.Thread(target=self._loop, daemon=True)
        self.worker.start()
        self.root.protocol("WM_DELETE_WINDOW", self.close)

    def symbols(self) -> list[str]:
        with self._lock:
            return list(self._symbols)

    def set_symbols(self, symbols: list[str]) -> None:
        with self._lock:
            self._symbols = list(symbols)
        self._save_state()
        self._rebuild_rows()
        self.refresh_now()

    def _rebuild_rows(self) -> None:
        for child in self.rows_frame.winfo_children():
            child.destroy()
        self.row_labels = {}
        symbols = self.symbols()
        name_width = max((len(symbol) for symbol in symbols), default=4)
        if not symbols:
            empty = tk.Label(self.rows_frame, text="右键可设置或退出。", bg=BG, fg=MUTED, font=(FAMILY, 10))
            empty.pack(anchor="w")
            self._bind_drag(empty)
            empty.bind("<Button-3>", self._popup)
            return
        for symbol in symbols:
            row = tk.Frame(self.rows_frame, bg=BG)
            row.pack(fill="x", pady=4)
            name = tk.Label(row, text=symbol, bg=BG, fg=INK, font=(FAMILY, 11, "bold"), width=name_width, anchor="w")
            price = tk.Label(row, text="获取中", bg=BG, fg=INK, font=("Consolas", 12), width=14, anchor="e")
            change = tk.Label(row, text="--", bg=BG, fg=FLAT, font=("Consolas", 11), width=8, anchor="w")
            name.pack(side="left")
            price.pack(side="left", padx=(18, 0))
            change.pack(side="left", padx=(16, 0))
            self.row_labels[symbol] = (price, change)
            for widget in (row, name, price, change):
                self._bind_drag(widget)
                widget.bind("<Button-3>", self._popup)
                widget.bind("<Double-Button-1>", lambda _event: self.refresh_now())
        self.root.update_idletasks()
        self._keep_on_screen()
        self._request_paint()

    def _bind_drag(self, widget: tk.Widget) -> None:
        widget.bind("<ButtonPress-1>", self._press)
        widget.bind("<B1-Motion>", self._drag_to)
        widget.bind("<ButtonRelease-1>", self._release)

    def _press(self, event: tk.Event) -> None:
        self._drag = (event.x_root - self.root.winfo_x(), event.y_root - self.root.winfo_y())

    def _drag_to(self, event: tk.Event) -> None:
        if self._drag is None:
            return
        x = event.x_root - self._drag[0]
        y = event.y_root - self._drag[1]
        self.root.geometry(f"+{x}+{y}")

    def _release(self, _event: tk.Event) -> None:
        self._drag = None
        self._save_state()

    def _popup(self, event: tk.Event) -> None:
        self.menu.tk_popup(event.x_root, event.y_root)

    def _place(self) -> None:
        x, y = self._saved_x, self._saved_y
        if x is None or y is None:
            x = self.root.winfo_screenwidth() - self.root.winfo_width() - 24
            y = 48
        x, y = self._clamp(x, y)
        self.root.geometry(f"+{x}+{y}")

    def _keep_on_screen(self) -> None:
        self.root.update_idletasks()
        x, y = self._clamp(self.root.winfo_x(), self.root.winfo_y())
        self.root.geometry(f"+{x}+{y}")

    def _clamp(self, x: int, y: int) -> tuple[int, int]:
        width = max(self.root.winfo_width(), 1)
        height = max(self.root.winfo_height(), 1)
        x = min(max(0, x), max(0, self.root.winfo_screenwidth() - width))
        y = min(max(0, y), max(0, self.root.winfo_screenheight() - height))
        return x, y

    def _save_state(self) -> None:
        APP_DIR.mkdir(parents=True, exist_ok=True)
        payload = {"x": self.root.winfo_x(), "y": self.root.winfo_y(), "symbols": self.symbols()}
        STATE_PATH.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    def open_settings(self) -> None:
        if self._settings is not None and self._settings.winfo_exists():
            self._settings.lift()
            self._settings.focus_force()
            return
        SettingsWindow(self)

    def refresh_now(self) -> None:
        threading.Thread(target=self._fetch_and_show, daemon=True).start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._fetch_and_show()
            self._stop.wait(INTERVAL_SECONDS)

    def _fetch_and_show(self) -> None:
        if not self._fetching.acquire(blocking=False):
            return
        try:
            symbols = self.symbols()
            if not symbols:
                return
            try:
                quotes = fetch_quotes(symbols)
            except (urllib.error.URLError, OSError, KeyError, IndexError, ValueError, json.JSONDecodeError):
                self._post(self._show_error)
                return
            self._post(lambda: self._show_quotes(quotes))
        finally:
            self._fetching.release()

    def _post(self, callback) -> None:
        if self._stop.is_set():
            return
        try:
            self.root.after(0, callback)
        except tk.TclError:
            pass

    def _show_quotes(self, quotes: list[tuple[str, Decimal | None, Decimal | None]]) -> None:
        if self._stop.is_set():
            return
        for symbol, last, change in quotes:
            labels = self.row_labels.get(symbol)
            if labels is None:
                continue
            price_label, change_label = labels
            if last is None:
                price_label.configure(text="无行情", fg=MUTED)
                change_label.configure(text="--", fg=FLAT)
                continue
            text, color = format_change(change)
            price_label.configure(text=format_price(last), fg=INK)
            change_label.configure(text=text, fg=color)
        self._request_paint()

    def _show_error(self) -> None:
        if self._stop.is_set():
            return
        for price_label, _change_label in self.row_labels.values():
            if price_label.cget("text") == "获取中":
                price_label.configure(text="暂无价格", fg=MUTED)
        self._request_paint()

    def _request_paint(self) -> None:
        if sys.platform != "win32" or self._paint_after is not None:
            return
        try:
            self._paint_after = self.root.after(16, self._paint_layer)
        except tk.TclError:
            self._paint_after = None

    def _paint_layer(self) -> None:
        self._paint_after = None
        if self._painting or self._stop.is_set():
            return
        self._painting = True
        try:
            self.root.update_idletasks()
            width = self.root.winfo_width()
            height = self.root.winfo_height()
            origin_x = self.root.winfo_rootx()
            origin_y = self.root.winfo_rooty()
            labels = []
            for widget in self._text_widgets():
                font = widget.cget("font")
                family, size, bold = FAMILY, 15.0, False
                if isinstance(font, tuple) and len(font) >= 2:
                    family = str(font[0])
                    size = abs(float(font[1])) * self.root.winfo_fpixels("1i") / 72
                    bold = "bold" in font
                labels.append(
                    (
                        widget.winfo_rootx() - origin_x,
                        widget.winfo_rooty() - origin_y,
                        widget.winfo_width(),
                        widget.winfo_height(),
                        widget.cget("text"),
                        str(widget.cget("fg")),
                        family,
                        size,
                        bold,
                        str(widget.cget("anchor")),
                    )
                )
            hwnd = int(self.root.winfo_id())
            parent = _window_parent(hwnd)
            present_layered_text(parent or hwnd, width, height, labels)
            self._layered = True
        except (OSError, tk.TclError, ValueError):
            if not self._layered:
                try:
                    self.root.attributes("-alpha", 0.1)
                except tk.TclError:
                    pass
        finally:
            self._painting = False

    def _text_widgets(self):
        widgets = []
        for row in self.rows_frame.winfo_children():
            if isinstance(row, tk.Label):
                widgets.append(row)
                continue
            for child in row.winfo_children():
                if isinstance(child, tk.Label):
                    widgets.append(child)
        return widgets

    def close(self) -> None:
        self._stop.set()
        try:
            self._save_state()
        except tk.TclError:
            pass
        if self._settings is not None:
            try:
                self._settings.destroy()
            except tk.TclError:
                pass
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


class SettingsWindow:
    def __init__(self, owner: FloatWindow) -> None:
        self.owner = owner
        window = tk.Toplevel(owner.root)
        self.window = window
        owner._settings = window
        window.title("设置")
        window.configure(bg="#f4f4f4")
        window.attributes("-topmost", True)
        window.resizable(False, False)
        window.protocol("WM_DELETE_WINDOW", self.close)

        tk.Label(window, text="添加或移除币种，浮窗会显示对应的 USDT 价格。", bg="#f4f4f4").pack(anchor="w", padx=12, pady=(12, 6))
        form = tk.Frame(window, bg="#f4f4f4")
        form.pack(fill="x", padx=12)
        self.entry = tk.Entry(form, width=16, font=(FAMILY, 11))
        self.entry.pack(side="left")
        self.entry.bind("<Return>", lambda _event: self.add_symbol())
        self.add_button = tk.Button(form, text="添加", command=self.add_symbol)
        self.add_button.pack(side="left", padx=(8, 0))

        self.listbox = tk.Listbox(window, height=8, width=28, font=(FAMILY, 11), activestyle="none")
        self.listbox.pack(fill="x", padx=12, pady=8)
        for symbol in owner.symbols():
            self.listbox.insert("end", symbol)
        tk.Button(window, text="移除选中", command=self.remove_symbol).pack(anchor="e", padx=12)
        self.message = tk.Label(window, text="代码例如 ETH、SOL。", bg="#f4f4f4", fg="#555555")
        self.message.pack(anchor="w", padx=12, pady=(6, 12))

        window.update_idletasks()
        x = owner.root.winfo_x()
        y = owner.root.winfo_y() + owner.root.winfo_height() + 8
        window.geometry(f"+{x}+{y}")
        self.entry.focus_set()

    def add_symbol(self) -> None:
        try:
            symbol = normalize_symbol(self.entry.get())
        except ValueError as error:
            self.message.configure(text=str(error), fg="#a33b32")
            return
        if symbol in self.owner.symbols():
            self.message.configure(text="已经在列表里。", fg="#a33b32")
            return
        self.add_button.configure(state="disabled")
        self.message.configure(text="正在查找…", fg="#555555")
        threading.Thread(target=self._confirm_add, args=(symbol,), daemon=True).start()

    def _confirm_add(self, symbol: str) -> None:
        try:
            exists = symbol_exists(symbol)
            error = ""
        except (urllib.error.URLError, OSError, KeyError, ValueError, json.JSONDecodeError):
            exists = False
            error = "网络不好，稍后再试。"
        self.owner._post(lambda: self._finish_add(symbol, exists, error))

    def _finish_add(self, symbol: str, exists: bool, error: str) -> None:
        if not self.window.winfo_exists():
            return
        self.add_button.configure(state="normal")
        if error:
            self.message.configure(text=error, fg="#a33b32")
            return
        if not exists:
            self.message.configure(text="欧易没有这个币的 USDT 交易对。", fg="#a33b32")
            return
        symbols = self.owner.symbols()
        symbols.append(symbol)
        self.owner.set_symbols(symbols)
        self.listbox.insert("end", symbol)
        self.entry.delete(0, "end")
        self.message.configure(text=f"已添加 {symbol}。", fg="#1f7a45")

    def remove_symbol(self) -> None:
        selected = self.listbox.curselection()
        if not selected:
            self.message.configure(text="先选中要移除的币。", fg="#a33b32")
            return
        index = selected[0]
        symbol = self.listbox.get(index)
        self.listbox.delete(index)
        symbols = [self.listbox.get(row) for row in range(self.listbox.size())]
        self.owner.set_symbols(symbols)
        self.message.configure(text=f"已移除 {symbol}。", fg="#1f7a45")

    def close(self) -> None:
        self.owner._settings = None
        self.window.destroy()


def main() -> None:
    lock = hold_single_instance()
    if lock is None:
        return
    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (AttributeError, OSError):
        pass
    FloatWindow().run()


if __name__ == "__main__":
    main()
