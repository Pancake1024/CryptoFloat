"""Always-on-top window for selected USDT crypto prices."""

from __future__ import annotations

import json
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import tkinter as tk

from crypto_ai import DEFAULT_BASE_URL, DEFAULT_MODEL, AdviceError, advise, probe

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
CANDLE_URL = "https://www.okx.com/api/v5/market/candles?instId={inst_id}&bar=1H&limit=24"

BG = "#1c1c1c"
INK = "#f3f3f3"
MUTED = "#8d8d8d"
UP = "#e15b4c"
DOWN = "#2f9d6a"
FLAT = "#b0b0b0"
ACTION_COLOR = {"买入": UP, "卖出": DOWN, "观望": FLAT}
FAMILY = "Microsoft YaHei UI"
ANALYSIS_NOTE = (
    "买卖只看现价在最近 24 根 1 小时 K 线里的位置。\n"
    "位置 = (现价 − 最低价) / (最高价 − 最低价)。0% 是这段最低，100% 是这段最高，只取整数。\n"
    "0%–29% 买入，30%–70% 观望，71%–100% 卖出。没有小时线时观望。\n"
    "浮窗上的买入价、卖出价是这段区间的 30% 和 70%。\n"
    "今日涨跌和每小时成交量会一并发给模型，但不改变买卖动作。成交量只写进说明。\n"
    "说明只用一句中文，不超过 40 个字，只讲位置和相关小时的成交量。\n"
    "不会自动下单，也不保证盈亏。"
)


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


def price_snapshot(symbol: str) -> dict:
    _symbol, last, change = _quote_for(symbol)
    change_text, _color = format_change(change)
    candles = _hourly_candles(symbol)
    high = max((candle["high"] for candle in candles), default=None)
    low = min((candle["low"] for candle in candles), default=None)
    snapshot = {
        "symbol": symbol,
        "last": format_price(last) if last is not None else "无",
        "change": change_text,
        "bars": [_bar_for_advice(candle) for candle in candles],
    }
    if last is None or high is None or low is None or high <= low:
        snapshot.update(high="无", low="无", position="没有小时线")
        return snapshot
    position = (last - low) / (high - low) * Decimal(100)
    snapshot.update(
        high=format_price(high),
        low=format_price(low),
        position=f"{int(position)}%（0%是最低，100%是最高）",
    )
    return snapshot


def _hourly_bounds(symbol: str) -> tuple[Decimal | None, Decimal | None]:
    candles = _hourly_candles(symbol)
    if not candles:
        return None, None
    return max(candle["high"] for candle in candles), min(candle["low"] for candle in candles)


_BEIJING = timezone(timedelta(hours=8))


def _hourly_candles(symbol: str) -> list[dict]:
    try:
        payload = _get_json(CANDLE_URL.format(inst_id=inst_id(symbol)))
    except (urllib.error.URLError, OSError, KeyError, ValueError, json.JSONDecodeError):
        return []
    if payload.get("code") != "0":
        return []
    candles: list[dict] = []
    for item in payload.get("data") or []:
        try:
            candles.append(
                {
                    "ts": int(item[0]),
                    "high": Decimal(item[2]),
                    "low": Decimal(item[3]),
                    "volume": Decimal(item[5]),
                    "turnover": Decimal(item[6]),
                    "closed": str(item[8]) == "1" if len(item) > 8 else True,
                }
            )
        except (IndexError, TypeError, ValueError, ArithmeticError):
            continue
    candles.reverse()
    return candles


def _bar_for_advice(candle: dict) -> dict:
    moment = datetime.fromtimestamp(candle["ts"] / 1000, _BEIJING)
    return {
        "time": moment.strftime("%m-%d %H:%M"),
        "high": format_price(candle["high"]),
        "low": format_price(candle["low"]),
        "volume": format_price(candle["volume"]),
        "turnover": format_price(candle["turnover"]),
        "closed": bool(candle["closed"]),
    }


def level_prices(high: Decimal, low: Decimal) -> tuple[Decimal, Decimal] | None:
    if high <= low:
        return None
    span = high - low
    return low + span * Decimal("0.30"), low + span * Decimal("0.70")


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
    return {
        "x": _int_or_none(data.get("x")),
        "y": _int_or_none(data.get("y")),
        "symbols": symbols,
        "autoCollapse": data.get("autoCollapse") is not False,
        "interval": _clean_interval(data.get("interval")),
        "aiKey": _clean_text(data.get("aiKey")),
        "aiBase": _clean_text(data.get("aiBase")) or DEFAULT_BASE_URL,
        "aiModel": _clean_text(data.get("aiModel")) or DEFAULT_MODEL,
        "analysisInterval": _clean_analysis_interval(data.get("analysisInterval")),
        "analysisEnabled": data.get("analysisEnabled") is True,
    }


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


def _clean_text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _clean_interval(value) -> int:
    try:
        seconds = int(value)
    except (TypeError, ValueError):
        return INTERVAL_SECONDS
    return min(3600, max(1, seconds))


def _clean_analysis_interval(value) -> int:
    try:
        seconds = int(value)
    except (TypeError, ValueError):
        return 0
    return min(366 * 24 * 3600, max(0, seconds))


def _split_duration(seconds: int) -> tuple[int, int, int, int]:
    days, remain = divmod(max(0, seconds), 24 * 3600)
    hours, remain = divmod(remain, 3600)
    minutes, secs = divmod(remain, 60)
    return days, hours, minutes, secs


def format_countdown(seconds: int) -> str:
    days, hours, minutes, secs = _split_duration(seconds)
    clock = f"{hours:02d}:{minutes:02d}:{secs:02d}"
    if days:
        return f"{days}天 {clock}"
    return clock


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
        self._autohide = bool(state["autoCollapse"])
        self._interval = _clean_interval(state["interval"])
        self._ai_key = state["aiKey"]
        self._ai_base = state["aiBase"]
        self._ai_model = state["aiModel"]
        self._analysis_interval = _clean_analysis_interval(state["analysisInterval"])
        self._analysis_enabled = bool(state["analysisEnabled"])
        self._levels: dict[str, tuple[str, str]] = {}
        self._levels_at = 0.0
        self._analysis_next = 0.0
        self._analysis_after: str | None = None
        self._settings_view: SettingsWindow | None = None
        self._advice_view: AdviceWindow | None = None
        self._advising = threading.Lock()
        self._last_fetch = 0.0
        self._wake = threading.Event()
        self._lock = threading.Lock()
        self._fetching = threading.Lock()
        self._stop = threading.Event()
        self._drag: tuple[int, int] | None = None
        self._settings: tk.Toplevel | None = None
        self._paint_after: str | None = None
        self._painting = False
        self._layered = False
        self._dock: str | None = None
        self._collapsed = False
        self._home_y = 0
        self._hide_after: str | None = None
        self._slide_after: str | None = None
        self.row_labels: dict[str, tuple[tk.Label, tk.Label, tk.Label, tk.Label, tk.Label, tk.Label]] = {}

        self.shell = tk.Frame(self.root, bg=BG, highlightthickness=0)
        self.shell.pack(fill="both", expand=True, padx=4, pady=4)

        self.rows_frame = tk.Frame(self.shell, bg=BG)
        self.rows_frame.pack(fill="x", padx=12, pady=(8, 2))
        self._bind_drag(self.rows_frame)
        self.rows_frame.bind("<Button-3>", self._popup)
        self.rows_frame.bind("<Double-Button-1>", lambda _event: self.refresh_now())
        self.countdown_label = tk.Label(self.shell, text="", bg=BG, fg=MUTED, font=(FAMILY, 9), anchor="w")
        self.countdown_label.pack(fill="x", padx=12, pady=(0, 8))
        self._bind_drag(self.countdown_label)
        self.countdown_label.bind("<Button-3>", self._popup)
        self._bind_autohide(self.root)
        self._bind_autohide(self.shell)
        self._rebuild_rows()

        menu = tk.Menu(self.root, tearoff=0)
        menu.add_command(label="立即刷新", command=self.refresh_now)
        menu.add_command(label="分析", command=self.analyze_now)
        menu.add_command(label="设置", command=self.open_settings)
        menu.add_command(label="常驻" if self._autohide else "自动收起", command=self._toggle_autohide)
        self._autohide_index = menu.index("end")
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
        self._snap_edge()
        self._request_paint()
        self._reset_analysis_countdown()
        self._analysis_after = self.root.after(1000, self._tick_analysis)
        self.worker = threading.Thread(target=self._loop, daemon=True)
        self.worker.start()
        self.root.protocol("WM_DELETE_WINDOW", self.close)

    def symbols(self) -> list[str]:
        with self._lock:
            return list(self._symbols)

    def _toggle_autohide(self) -> None:
        self.set_autohide(not self._autohide)

    def set_autohide(self, enabled: bool) -> None:
        self._autohide = bool(enabled)
        self.menu.entryconfigure(self._autohide_index, label="常驻" if self._autohide else "自动收起")
        self._save_state()
        self._cancel_hide()
        self._cancel_slide()
        if self._drag is not None or not self._dock:
            self._set_collapsed(False)
            return
        if self._autohide and not self._pointer_inside():
            self._slide_toward(self._collapsed_y(), True)
            return
        if self.root.winfo_y() != self._home_y:
            if self._collapsed:
                self._refresh_if_due()
            self._slide_toward(self._home_y, False)
            return
        self._set_collapsed(False)

    def interval_seconds(self) -> int:
        return self._interval

    def set_interval(self, seconds: int) -> None:
        self._interval = _clean_interval(seconds)
        self._save_state()
        self._wake.set()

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
            empty.grid(row=0, column=0, sticky="w")
            self._bind_drag(empty)
            empty.bind("<Button-3>", self._popup)
            return
        for index, symbol in enumerate(symbols):
            name = tk.Label(self.rows_frame, text=symbol, bg=BG, fg=INK, font=(FAMILY, 11, "bold"), width=name_width, anchor="w")
            price = tk.Label(self.rows_frame, text="获取中", bg=BG, fg=INK, font=("Consolas", 12), width=14, anchor="e")
            change = tk.Label(self.rows_frame, text="--", bg=BG, fg=FLAT, font=("Consolas", 11), width=8, anchor="w")
            buy_tag = tk.Label(self.rows_frame, text="买", bg=BG, fg=MUTED, font=(FAMILY, 11))
            buy = tk.Label(self.rows_frame, text="--", bg=BG, fg=MUTED, font=("Consolas", 11), anchor="e")
            sell_tag = tk.Label(self.rows_frame, text="卖", bg=BG, fg=MUTED, font=(FAMILY, 11))
            sell = tk.Label(self.rows_frame, text="--", bg=BG, fg=MUTED, font=("Consolas", 11), anchor="e")
            name.grid(row=index, column=0, sticky="w", pady=4)
            price.grid(row=index, column=1, sticky="e", padx=(18, 0), pady=4)
            change.grid(row=index, column=2, sticky="w", padx=(16, 0), pady=4)
            buy_tag.grid(row=index, column=3, sticky="w", padx=(16, 0), pady=4)
            buy.grid(row=index, column=4, sticky="e", padx=(6, 0), pady=4)
            sell_tag.grid(row=index, column=5, sticky="w", padx=(16, 0), pady=4)
            sell.grid(row=index, column=6, sticky="e", padx=(6, 0), pady=4)
            self.row_labels[symbol] = (price, change, buy_tag, buy, sell_tag, sell)
            self._paint_levels(buy_tag, buy, sell_tag, sell, self._levels.get(symbol))
            for widget in (name, price, change, buy_tag, buy, sell_tag, sell):
                self._bind_drag(widget)
                widget.bind("<Button-3>", self._popup)
                widget.bind("<Double-Button-1>", lambda _event: self.refresh_now())
        self.rows_frame.grid_columnconfigure(4, uniform="level", minsize=0)
        self.rows_frame.grid_columnconfigure(6, uniform="level", minsize=0)
        self._sync_level_columns()
        self._fit_float()

    def _bind_drag(self, widget: tk.Widget) -> None:
        widget.bind("<ButtonPress-1>", self._press)
        widget.bind("<B1-Motion>", self._drag_to)
        widget.bind("<ButtonRelease-1>", self._release)
        self._bind_autohide(widget)

    def _bind_autohide(self, widget: tk.Widget) -> None:
        widget.bind("<Enter>", self._pointer_enter, add="+")
        widget.bind("<Leave>", self._pointer_leave, add="+")

    def _press(self, event: tk.Event) -> None:
        self._cancel_slide()
        self._cancel_hide()
        if self._collapsed:
            self._refresh_if_due()
        self._set_collapsed(False)
        self._drag = (event.x_root - self.root.winfo_x(), event.y_root - self.root.winfo_y())

    def _drag_to(self, event: tk.Event) -> None:
        if self._drag is None:
            return
        x = event.x_root - self._drag[0]
        y = event.y_root - self._drag[1]
        x, y = self._clamp(x, y, event.x_root, event.y_root)
        self.root.geometry(f"+{x}+{y}")

    def _release(self, _event: tk.Event) -> None:
        self._drag = None
        self._snap_edge()
        self._save_state()

    def _pointer_enter(self, _event: tk.Event | None = None) -> None:
        self._cancel_hide()
        if self._drag is None and self._dock and self._collapsed:
            self._refresh_if_due()
            self._slide_toward(self._home_y, False)

    def _pointer_leave(self, _event: tk.Event | None = None) -> None:
        self._schedule_collapse()

    def _schedule_collapse(self) -> None:
        self._cancel_hide()
        if not self._autohide or self._drag is not None or not self._dock or self._collapsed:
            return
        try:
            self._hide_after = self.root.after(180, self._collapse_if_outside)
        except tk.TclError:
            self._hide_after = None

    def _collapse_if_outside(self) -> None:
        self._hide_after = None
        if not self._autohide or self._drag is not None or not self._dock or self._pointer_inside():
            return
        self._slide_toward(self._collapsed_y(), True)

    def _pointer_inside(self) -> bool:
        x, y = self.root.winfo_pointerxy()
        if self._rect_contains(self.root, x, y):
            return True
        windows = [self._settings]
        if self._advice_view is not None:
            windows.append(self._advice_view.window)
        for window in windows:
            if window is not None and window.winfo_exists() and self._rect_contains(window, x, y):
                return True
        return False

    def _rect_contains(self, widget: tk.Widget, x: int, y: int) -> bool:
        left = widget.winfo_rootx()
        top = widget.winfo_rooty()
        return left <= x < left + widget.winfo_width() and top <= y < top + widget.winfo_height()

    def _cancel_hide(self) -> None:
        if self._hide_after is not None:
            self.root.after_cancel(self._hide_after)
            self._hide_after = None

    def _cancel_slide(self) -> None:
        if self._slide_after is not None:
            self.root.after_cancel(self._slide_after)
            self._slide_after = None

    def _snap_edge(self) -> None:
        _left, top, _right, bottom = self._work_area()
        x = self.root.winfo_x()
        y = self.root.winfo_y()
        height = max(self.root.winfo_height(), 1)
        if abs(y - top) <= 32:
            y = top
            self._dock = "top"
        elif abs((y + height) - bottom) <= 32:
            y = bottom - height
            self._dock = "bottom"
        else:
            self._dock = None
        self._home_y = y
        self._set_collapsed(False)
        self.root.geometry(f"+{x}+{y}")

    def _collapsed_y(self) -> int:
        _left, top, _right, bottom = self._work_area()
        height = max(self.root.winfo_height(), 1)
        if self._dock == "top":
            return top - height + 8
        return bottom - 8

    def _slide_toward(self, target: int, collapsed: bool) -> None:
        self._cancel_slide()
        y = self.root.winfo_y()
        if y == target:
            self._set_collapsed(collapsed)
            return
        delta = target - y
        step = delta if abs(delta) <= 10 else int(delta * 0.35)
        if step == 0:
            step = 1 if delta > 0 else -1
        self.root.geometry(f"+{self.root.winfo_x()}+{y + step}")
        self.root.update_idletasks()
        if self.root.winfo_y() == y:
            self._set_collapsed(collapsed)
            return
        try:
            self._slide_after = self.root.after(12, lambda: self._slide_toward(target, collapsed))
        except tk.TclError:
            self._slide_after = None

    def _work_area(self) -> tuple[int, int, int, int]:
        if sys.platform == "win32":
            import ctypes

            class RECT(ctypes.Structure):
                _fields_ = [
                    ("left", ctypes.c_long),
                    ("top", ctypes.c_long),
                    ("right", ctypes.c_long),
                    ("bottom", ctypes.c_long),
                ]

            rect = RECT()
            ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(rect), 0)
            return rect.left, rect.top, rect.right, rect.bottom
        return 0, 0, self.root.winfo_screenwidth(), self.root.winfo_screenheight()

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

    def _clamp(self, x: int, y: int, anchor_x: int | None = None, anchor_y: int | None = None) -> tuple[int, int]:
        width = max(self.root.winfo_width(), 1)
        height = max(self.root.winfo_height(), 1)
        if anchor_x is None or anchor_y is None:
            anchor_x = x + width // 2
            anchor_y = y + height // 2
        left, top, right, bottom = self._monitor_at(int(anchor_x), int(anchor_y))
        x = min(max(left, x), max(left, right - width))
        y = min(max(top, y), max(top, bottom - height))
        return x, y

    def _monitor_at(self, x: int, y: int) -> tuple[int, int, int, int]:
        fallback = (0, 0, self.root.winfo_screenwidth(), self.root.winfo_screenheight())
        if sys.platform != "win32":
            return fallback
        import ctypes

        class POINT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_long),
                ("top", ctypes.c_long),
                ("right", ctypes.c_long),
                ("bottom", ctypes.c_long),
            ]

        class MONITORINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", ctypes.c_ulong),
                ("rcMonitor", RECT),
                ("rcWork", RECT),
                ("dwFlags", ctypes.c_ulong),
            ]

        user32 = ctypes.windll.user32
        user32.MonitorFromPoint.argtypes = [POINT, ctypes.c_uint]
        user32.MonitorFromPoint.restype = ctypes.c_void_p
        user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(MONITORINFO)]
        user32.GetMonitorInfoW.restype = ctypes.c_int
        info = MONITORINFO()
        info.cbSize = ctypes.sizeof(MONITORINFO)
        monitor = user32.MonitorFromPoint(POINT(x, y), 2)
        if not monitor or not user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            return fallback
        rect = info.rcWork
        return rect.left, rect.top, rect.right, rect.bottom

    def _save_state(self) -> None:
        APP_DIR.mkdir(parents=True, exist_ok=True)
        y = self._home_y if self._dock else self.root.winfo_y()
        payload = {
            "x": self.root.winfo_x(),
            "y": y,
            "symbols": self.symbols(),
            "autoCollapse": self._autohide,
            "interval": self._interval,
            "aiKey": self._ai_key,
            "aiBase": self._ai_base,
            "aiModel": self._ai_model,
            "analysisInterval": self._analysis_interval,
            "analysisEnabled": self._analysis_enabled,
        }
        STATE_PATH.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    def open_settings(self) -> None:
        if self._settings is not None and self._settings.winfo_exists():
            self._settings.lift()
            self._settings.focus_force()
            return
        SettingsWindow(self)

    def set_ai(self, key: str, base: str, model: str) -> None:
        self._ai_key = key.strip()
        self._ai_base = base.strip() or DEFAULT_BASE_URL
        self._ai_model = model.strip() or DEFAULT_MODEL
        self._save_state()

    def analysis_interval_seconds(self) -> int:
        return self._analysis_interval

    def analysis_enabled(self) -> bool:
        return self._analysis_enabled

    def set_analysis_enabled(self, enabled: bool) -> None:
        self._analysis_enabled = bool(enabled)
        if self._analysis_enabled and self._analysis_interval > 0:
            self._reset_analysis_countdown()
        else:
            self._analysis_next = 0
            self._refresh_countdown()
        self._save_state()
        self._sync_level_columns()
        self._fit_float()
        if self._analysis_enabled:
            self._levels_at = 0
            self.refresh_now()

    def _sync_level_columns(self) -> None:
        for _price, _change, buy_tag, buy_label, sell_tag, sell_label in self.row_labels.values():
            for widget in (buy_tag, buy_label, sell_tag, sell_label):
                if self._analysis_enabled:
                    widget.grid()
                else:
                    widget.grid_remove()

    def _fit_float(self) -> None:
        self.root.update_idletasks()
        if self._collapsed and self._dock:
            self.root.geometry(f"+{self.root.winfo_x()}+{self._collapsed_y()}")
        else:
            self._keep_on_screen()
        self._request_paint()

    def set_analysis_interval(self, seconds: int) -> None:
        self._analysis_interval = _clean_analysis_interval(seconds)
        self._reset_analysis_countdown()
        self._save_state()

    def analyze_now(self) -> None:
        if not self._ai_key:
            self.open_settings()
            view = getattr(self, "_settings_view", None)
            if view is not None:
                view.message.configure(text="先填写 AI 密钥。", fg="#a33b32")
            return
        if self._analysis_enabled and self._analysis_interval > 0:
            self._reset_analysis_countdown()
        if not self._advising.acquire(blocking=False):
            self._show_advice_status("上一次分析还没结束。")
            return
        self._show_advice_status("正在看最近 24 小时的价格…")
        threading.Thread(target=self._analyze, daemon=True).start()

    def _reset_analysis_countdown(self) -> None:
        if self._analysis_interval <= 0:
            self._analysis_next = 0
        else:
            self._analysis_next = time.monotonic() + self._analysis_interval
        self._refresh_countdown()

    def _refresh_countdown(self) -> None:
        if not hasattr(self, "countdown_label"):
            return
        if not self._analysis_enabled:
            text = "分析已停止"
        elif self._analysis_interval <= 0:
            text = "请设置分析间隔"
        else:
            remaining = max(0, int(self._analysis_next - time.monotonic() + 0.999))
            text = f"下次分析 {format_countdown(remaining)}"
        if self.countdown_label.cget("text") != text:
            self.countdown_label.configure(text=text)
            self._request_paint()

    def _tick_analysis(self) -> None:
        if self._stop.is_set():
            return
        if (
            self._analysis_enabled
            and self._analysis_interval > 0
            and time.monotonic() >= self._analysis_next
        ):
            if self._advising.locked():
                pass
            elif self._ai_key and self.symbols():
                self.analyze_now()
            else:
                self._reset_analysis_countdown()
        self._refresh_countdown()
        try:
            self._analysis_after = self.root.after(1000, self._tick_analysis)
        except tk.TclError:
            self._analysis_after = None

    def _analyze(self) -> None:
        try:
            symbols = self.symbols()
            if not symbols:
                self._post(lambda: self._show_advice_status("先在设置里添加币种。"))
                return
            snapshots = [price_snapshot(symbol) for symbol in symbols]
            try:
                items = advise(self._ai_key, self._ai_base, self._ai_model, snapshots)
            except AdviceError as error:
                message = str(error)
                self._post(lambda: self._show_advice_status(message))
                return
            except (OSError, ValueError, TypeError):
                self._post(lambda: self._show_advice_status("分析失败，稍后再试。"))
                return
            self._post(lambda: self._show_advice(items))
        finally:
            self._advising.release()

    def _ensure_advice(self) -> AdviceWindow:
        if self._advice_view is not None and self._advice_view.window.winfo_exists():
            return self._advice_view
        self._advice_view = AdviceWindow(self)
        return self._advice_view

    def _show_advice_status(self, text: str) -> None:
        self._ensure_advice().show_status(text)

    def _show_advice(self, items: list[dict]) -> None:
        self._ensure_advice().show_items(items)

    def refresh_now(self) -> None:
        threading.Thread(target=self._fetch_and_show, daemon=True).start()

    def _set_collapsed(self, collapsed: bool) -> None:
        collapsed = bool(collapsed)
        if self._collapsed == collapsed:
            return
        self._collapsed = collapsed
        if not collapsed:
            self._refresh_if_due()
        self._wake.set()

    def _refresh_if_due(self) -> None:
        elapsed = time.monotonic() - self._last_fetch if self._last_fetch else self.interval_seconds()
        if elapsed >= self.interval_seconds():
            self.refresh_now()

    def _loop(self) -> None:
        while not self._stop.is_set():
            if self._collapsed:
                self._wake.clear()
                if self._collapsed and not self._stop.is_set():
                    self._wake.wait()
                continue
            interval = self.interval_seconds()
            elapsed = time.monotonic() - self._last_fetch if self._last_fetch else interval
            if elapsed >= interval:
                self._fetch_and_show()
            if self._stop.is_set() or self._collapsed:
                continue
            remaining = interval - (time.monotonic() - self._last_fetch) if self._last_fetch else interval
            if remaining <= 0:
                remaining = 0.2
            if remaining > 0:
                self._wake.clear()
                if not self._collapsed and not self._stop.is_set():
                    self._wake.wait(remaining)

    def _fetch_and_show(self) -> None:
        if not self._fetching.acquire(blocking=False):
            return
        self._last_fetch = time.monotonic()
        try:
            symbols = self.symbols()
            if not symbols:
                return
            try:
                quotes = fetch_quotes(symbols)
            except (urllib.error.URLError, OSError, KeyError, IndexError, ValueError, json.JSONDecodeError):
                self._post(self._show_error)
                return
            levels = self._fresh_levels(symbols) if self._analysis_enabled else None
            self._post(lambda quotes=quotes, levels=levels: self._show_quotes(quotes, levels))
        finally:
            self._fetching.release()

    def _post(self, callback) -> None:
        if self._stop.is_set():
            return
        try:
            self.root.after(0, callback)
        except tk.TclError:
            pass

    def _fresh_levels(self, symbols: list[str]) -> dict[str, tuple[str, str]] | None:
        stale = time.monotonic() - self._levels_at >= 60
        if not stale and all(symbol in self._levels for symbol in symbols):
            return None
        levels: dict[str, tuple[str, str]] = {}
        for symbol in symbols:
            high, low = _hourly_bounds(symbol)
            prices = None if high is None or low is None else level_prices(high, low)
            if prices is None:
                previous = self._levels.get(symbol)
                if previous:
                    levels[symbol] = previous
                continue
            levels[symbol] = (format_price(prices[0]), format_price(prices[1]))
        return levels

    def _show_quotes(
        self,
        quotes: list[tuple[str, Decimal | None, Decimal | None]],
        levels: dict[str, tuple[str, str]] | None = None,
    ) -> None:
        if self._stop.is_set():
            return
        if levels is not None:
            self._levels = levels
            self._levels_at = time.monotonic()
        for symbol, last, change in quotes:
            labels = self.row_labels.get(symbol)
            if labels is None:
                continue
            price_label, change_label, buy_tag, buy_label, sell_tag, sell_label = labels
            if last is None:
                price_label.configure(text="无行情", fg=MUTED)
                change_label.configure(text="--", fg=FLAT)
            else:
                text, color = format_change(change)
                price_label.configure(text=format_price(last), fg=INK)
                change_label.configure(text=text, fg=color)
            self._paint_levels(buy_tag, buy_label, sell_tag, sell_label, self._levels.get(symbol))
        self._request_paint()

    def _paint_levels(
        self,
        buy_tag: tk.Label,
        buy_label: tk.Label,
        sell_tag: tk.Label,
        sell_label: tk.Label,
        cached: tuple[str, str] | None,
    ) -> None:
        if cached:
            buy_tag.configure(fg=UP)
            sell_tag.configure(fg=DOWN)
            buy_label.configure(text=cached[0], fg=UP)
            sell_label.configure(text=cached[1], fg=DOWN)
            return
        buy_tag.configure(fg=MUTED)
        sell_tag.configure(fg=MUTED)
        buy_label.configure(text="--", fg=MUTED)
        sell_label.configure(text="--", fg=MUTED)

    def _show_error(self) -> None:
        if self._stop.is_set():
            return
        for price_label, _change_label, _buy_tag, _buy_label, _sell_tag, _sell_label in self.row_labels.values():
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
        hidden = set()
        if not self._analysis_enabled:
            for labels in self.row_labels.values():
                hidden.update(labels[2:])
        for row in self.rows_frame.winfo_children():
            if row in hidden:
                continue
            if isinstance(row, tk.Label):
                widgets.append(row)
                continue
            for child in row.winfo_children():
                if isinstance(child, tk.Label):
                    widgets.append(child)
        widgets.append(self.countdown_label)
        return widgets

    def close(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._analysis_after is not None:
            try:
                self.root.after_cancel(self._analysis_after)
            except tk.TclError:
                pass
            self._analysis_after = None
        try:
            self._save_state()
        except tk.TclError:
            pass
        if self._settings is not None:
            try:
                self._settings.destroy()
            except tk.TclError:
                pass
        if self._advice_view is not None:
            try:
                self._advice_view.window.destroy()
            except tk.TclError:
                pass
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


class AdviceWindow:
    def __init__(self, owner: FloatWindow) -> None:
        window = tk.Toplevel(owner.root)
        self.window = window
        self.owner = owner
        window.title("分析")
        window.configure(bg="#f4f4f4")
        window.attributes("-topmost", True)
        window.resizable(False, False)
        window.protocol("WM_DELETE_WINDOW", self.close)
        self.body = tk.Frame(window, bg="#f4f4f4")
        self.body.pack(fill="both", expand=True, padx=12, pady=12)
        self.status = tk.Label(
            self.body,
            text="",
            bg="#f4f4f4",
            fg="#555555",
            justify="left",
            wraplength=360,
            font=(FAMILY, 10),
        )
        self.status.pack(anchor="w")
        self.rows = tk.Frame(self.body, bg="#f4f4f4")
        self.rows.pack(fill="x", pady=(8, 0))
        tk.Label(
            self.body,
            text=ANALYSIS_NOTE,
            bg="#f4f4f4",
            fg="#777777",
            justify="left",
            wraplength=420,
            font=(FAMILY, 9),
        ).pack(anchor="w", pady=(10, 0))
        self._placed = False

    def show_status(self, text: str) -> None:
        self._clear_rows()
        self.status.configure(text=text, fg="#555555")
        self._place_once()

    def show_items(self, items: list[dict]) -> None:
        self._clear_rows()
        self.status.configure(text="")
        for item in items:
            row = tk.Frame(self.rows, bg="#f4f4f4")
            row.pack(fill="x", pady=4)
            action = str(item.get("action") or "观望")
            tk.Label(
                row,
                text=str(item.get("symbol") or ""),
                width=8,
                anchor="w",
                bg="#f4f4f4",
                font=(FAMILY, 11, "bold"),
            ).pack(side="left")
            tk.Label(
                row,
                text=action,
                width=4,
                anchor="w",
                bg="#f4f4f4",
                fg=ACTION_COLOR.get(action, FLAT),
                font=(FAMILY, 11, "bold"),
            ).pack(side="left")
            tk.Label(
                row,
                text=str(item.get("reason") or ""),
                bg="#f4f4f4",
                fg="#333333",
                justify="left",
                wraplength=240,
                font=(FAMILY, 10),
            ).pack(side="left", fill="x", expand=True)
        self._place_once()

    def _clear_rows(self) -> None:
        if not self.window.winfo_exists():
            return
        for child in self.rows.winfo_children():
            child.destroy()

    def _place_once(self) -> None:
        if not self.window.winfo_exists():
            return
        self.window.update_idletasks()
        if self._placed:
            self.window.lift()
            return
        self._placed = True
        width = max(self.window.winfo_width(), 460)
        height = max(self.window.winfo_height(), 1)
        anchor_x = self.owner.root.winfo_x() + 10
        anchor_y = self.owner.root.winfo_y() + 10
        left, top, right, bottom = self.owner._monitor_at(anchor_x, anchor_y)
        x = self.owner.root.winfo_x() + self.owner.root.winfo_width() + 12
        y = self.owner.root.winfo_y()
        if x + width > right:
            x = self.owner.root.winfo_x()
            y = self.owner.root.winfo_y() + self.owner.root.winfo_height() + 8
        x = min(max(left, x), max(left, right - width))
        y = min(max(top, y), max(top, bottom - height))
        self.window.geometry(f"+{x}+{y}")
        self.window.lift()

    def close(self) -> None:
        if self.owner._advice_view is self:
            self.owner._advice_view = None
        self.window.destroy()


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
        owner._settings_view = self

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
        interval_row = tk.Frame(window, bg="#f4f4f4")
        interval_row.pack(fill="x", padx=12, pady=(10, 0))
        tk.Label(interval_row, text="更新价格时间", bg="#f4f4f4", font=(FAMILY, 11)).pack(side="left")
        self.interval_var = tk.StringVar(value=str(owner.interval_seconds()))
        self.interval_box = tk.Spinbox(
            interval_row,
            from_=1,
            to=3600,
            width=6,
            textvariable=self.interval_var,
            font=(FAMILY, 11),
            justify="right",
            command=self.apply_interval,
        )
        self.interval_box.pack(side="left", padx=(8, 4))
        tk.Label(interval_row, text="秒", bg="#f4f4f4", font=(FAMILY, 11)).pack(side="left")
        self.interval_box.bind("<Return>", lambda _event: self.apply_interval())
        self.interval_box.bind("<FocusOut>", lambda _event: self.apply_interval())

        tk.Label(window, text="AI 分析", bg="#f4f4f4", font=(FAMILY, 11, "bold")).pack(anchor="w", padx=12, pady=(12, 6))
        tk.Label(
            window,
            text=ANALYSIS_NOTE,
            bg="#f4f4f4",
            fg="#666666",
            justify="left",
            wraplength=320,
            font=(FAMILY, 9),
        ).pack(anchor="w", padx=12, pady=(0, 8))
        ai_form = tk.Frame(window, bg="#f4f4f4")
        ai_form.pack(fill="x", padx=12)
        self.ai_key = tk.StringVar(value=owner._ai_key)
        self.ai_base = tk.StringVar(value=owner._ai_base)
        self.ai_model = tk.StringVar(value=owner._ai_model)
        for label, variable, secret in (
            ("密钥", self.ai_key, True),
            ("接口", self.ai_base, False),
            ("模型", self.ai_model, False),
        ):
            row = tk.Frame(ai_form, bg="#f4f4f4")
            row.pack(fill="x", pady=2)
            tk.Label(row, text=label, width=4, anchor="w", bg="#f4f4f4", font=(FAMILY, 10)).pack(side="left")
            tk.Entry(row, textvariable=variable, show="*" if secret else "", font=(FAMILY, 10)).pack(
                side="left", fill="x", expand=True
            )
        self.analysis_enabled = tk.BooleanVar(value=owner.analysis_enabled())
        tk.Checkbutton(
            window,
            text="按间隔自动分析",
            variable=self.analysis_enabled,
            command=self._toggle_analysis,
            bg="#f4f4f4",
            activebackground="#f4f4f4",
            font=(FAMILY, 10),
        ).pack(anchor="w", padx=12, pady=(8, 0))
        analysis_row = tk.Frame(window, bg="#f4f4f4")
        analysis_row.pack(fill="x", padx=12, pady=(8, 0))
        tk.Label(analysis_row, text="分析间隔", bg="#f4f4f4", font=(FAMILY, 10)).pack(side="left")
        days, hours, minutes, seconds = _split_duration(owner.analysis_interval_seconds())
        self.analysis_days = tk.StringVar(value=str(days))
        self.analysis_hours = tk.StringVar(value=str(hours))
        self.analysis_minutes = tk.StringVar(value=str(minutes))
        self.analysis_seconds = tk.StringVar(value=str(seconds))
        for variable, unit in (
            (self.analysis_days, "天"),
            (self.analysis_hours, "时"),
            (self.analysis_minutes, "分"),
            (self.analysis_seconds, "秒"),
        ):
            box = tk.Entry(analysis_row, textvariable=variable, width=3, font=(FAMILY, 10), justify="right")
            box.pack(side="left", padx=(6, 0))
            box.bind("<Return>", lambda _event: self.apply_analysis_interval())
            box.bind("<FocusOut>", lambda _event: self.apply_analysis_interval())
            tk.Label(analysis_row, text=unit, bg="#f4f4f4", font=(FAMILY, 10)).pack(side="left", padx=(2, 0))
        ai_buttons = tk.Frame(window, bg="#f4f4f4")
        ai_buttons.pack(anchor="w", padx=12, pady=(6, 0))
        tk.Button(ai_buttons, text="测试连接", command=self.test_ai).pack(side="left")
        self.message = tk.Label(
            window,
            text="代码例如 ETH、SOL。",
            bg="#f4f4f4",
            fg="#555555",
            justify="left",
            wraplength=320,
        )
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

    def apply_interval(self) -> None:
        if not self.window.winfo_exists():
            return
        text = self.interval_var.get().strip()
        try:
            seconds = int(text)
        except ValueError:
            self.message.configure(text="更新价格时间请输入整数秒。", fg="#a33b32")
            return
        if seconds < 1 or seconds > 3600:
            self.message.configure(text="更新价格时间请填 1 到 3600 秒。", fg="#a33b32")
            return
        if seconds == self.owner.interval_seconds():
            return
        self.owner.set_interval(seconds)
        self.message.configure(text=f"更新价格时间已改为 {seconds} 秒。", fg="#1f7a45")

    def apply_ai(self) -> bool:
        if not self.window.winfo_exists():
            return False
        key = self.ai_key.get().strip()
        base = self.ai_base.get().strip() or DEFAULT_BASE_URL
        model = self.ai_model.get().strip() or DEFAULT_MODEL
        if key and (not base.startswith(("http://", "https://")) or not model):
            self.message.configure(text="填写密钥后，还需要 http 或 https 接口地址，以及模型名称。", fg="#a33b32")
            return False
        self.owner.set_ai(key, base, model)
        return True

    def _toggle_analysis(self) -> None:
        self.owner.set_analysis_enabled(bool(self.analysis_enabled.get()))

    def apply_analysis_interval(self) -> bool:
        if not self.window.winfo_exists():
            return False
        parts = []
        for variable in (self.analysis_days, self.analysis_hours, self.analysis_minutes, self.analysis_seconds):
            text = variable.get().strip() or "0"
            if not text.isdigit():
                self.message.configure(text="分析间隔请填 0 或正整数。", fg="#a33b32")
                return False
            parts.append(int(text))
        seconds = parts[0] * 86400 + parts[1] * 3600 + parts[2] * 60 + parts[3]
        if seconds > 366 * 24 * 3600:
            self.message.configure(text="分析间隔最长 366 天。", fg="#a33b32")
            return False
        if seconds == self.owner.analysis_interval_seconds():
            return True
        self.owner.set_analysis_interval(seconds)
        if seconds:
            self.message.configure(text=f"分析间隔已改为 {format_countdown(seconds)}。", fg="#1f7a45")
        else:
            self.message.configure(text="已关闭自动分析。", fg="#1f7a45")
        days, hours, minutes, secs = _split_duration(seconds)
        self.analysis_days.set(str(days))
        self.analysis_hours.set(str(hours))
        self.analysis_minutes.set(str(minutes))
        self.analysis_seconds.set(str(secs))
        return True

    def test_ai(self) -> None:
        if not self.apply_ai():
            return
        if not self.owner._ai_key:
            self.message.configure(text="先填写密钥。", fg="#a33b32")
            return
        self.message.configure(text="正在测试 AI 连接…", fg="#555555")
        key, base, model = self.owner._ai_key, self.owner._ai_base, self.owner._ai_model
        threading.Thread(target=self._probe_ai, args=(key, base, model), daemon=True).start()

    def _probe_ai(self, key: str, base: str, model: str) -> None:
        try:
            text = probe(key, base, model)
            color = "#1f7a45"
        except AdviceError as error:
            text = str(error)
            color = "#a33b32"
        self.owner._post(lambda: self._show_ai_message(text, color))

    def _show_ai_message(self, text: str, color: str) -> None:
        if self.window.winfo_exists():
            self.message.configure(text=text, fg=color)

    def close(self) -> None:
        try:
            self.apply_interval()
        except tk.TclError:
            pass
        try:
            if not self.apply_analysis_interval():
                return
        except tk.TclError:
            pass
        try:
            if not self.apply_ai():
                return
        except tk.TclError:
            pass
        self.owner._settings = None
        self.owner._settings_view = None
        self.window.destroy()
        self.owner._schedule_collapse()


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
