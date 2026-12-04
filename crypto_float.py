"""Always-on-top window for selected USDT crypto prices."""

from __future__ import annotations

import json
import socket
import sys
import threading
import urllib.error
import urllib.request
from datetime import datetime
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
TICKERS_URL = "https://www.okx.com/api/v5/market/tickers?instType=SPOT"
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
    try:
        payload = _get_json(TICKERS_URL)
        if payload.get("code") != "0":
            raise ValueError(payload.get("msg") or "行情暂时不可用。")
        by_id = {row.get("instId"): row for row in payload.get("data", [])}
        return [_quote_from_row(symbol, by_id.get(inst_id(symbol))) for symbol in symbols]
    except (urllib.error.URLError, TimeoutError, KeyError, ValueError, json.JSONDecodeError):
        quotes = []
        for symbol in symbols:
            try:
                row = _one_ticker(symbol)
            except (urllib.error.URLError, TimeoutError, KeyError, ValueError, json.JSONDecodeError):
                row = None
            quotes.append(_quote_from_row(symbol, row))
        if symbols and all(last is None for _symbol, last, _change in quotes):
            raise urllib.error.URLError("行情暂时不可用。")
        return quotes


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


class FloatWindow:
    def __init__(self) -> None:
        self.root = tk.Tk()
        self.root.title("CryptoFloat")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", 0.82)
        self.root.configure(bg=BG, highlightthickness=1, highlightbackground="#333333")
        state = load_state()
        self._symbols = list(state["symbols"])
        self._saved_x = state["x"]
        self._saved_y = state["y"]
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._drag: tuple[int, int] | None = None
        self._settings: tk.Toplevel | None = None
        self.row_labels: dict[str, tuple[tk.Label, tk.Label]] = {}

        bar = tk.Frame(self.root, bg=BG)
        bar.pack(fill="x", padx=10, pady=(6, 0))
        self.clock_label = tk.Label(bar, text="", bg=BG, fg=MUTED, font=(FAMILY, 9), width=5, anchor="w")
        self.clock_label.pack(side="left")
        settings = tk.Label(bar, text="设置", bg=BG, fg=INK, font=(FAMILY, 9), cursor="hand2")
        settings.pack(side="right")
        settings.bind("<Button-1>", lambda _event: self.open_settings())
        close = tk.Label(bar, text="×", bg=BG, fg=MUTED, font=(FAMILY, 12), cursor="hand2")
        close.pack(side="right", padx=(0, 8))
        close.bind("<Button-1>", lambda _event: self.close())
        self._bind_drag(bar)
        self._bind_drag(self.clock_label)

        self.rows_frame = tk.Frame(self.root, bg=BG)
        self.rows_frame.pack(fill="x", padx=10, pady=(2, 8))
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

        self.root.update_idletasks()
        self._place()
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
        if not symbols:
            empty = tk.Label(self.rows_frame, text="点右上角「设置」添加币种", bg=BG, fg=MUTED, font=(FAMILY, 10))
            empty.pack(anchor="w")
            self._bind_drag(empty)
            empty.bind("<Button-3>", self._popup)
            return
        for symbol in symbols:
            row = tk.Frame(self.rows_frame, bg=BG)
            row.pack(fill="x", pady=1)
            name = tk.Label(row, text=symbol, bg=BG, fg=INK, font=(FAMILY, 11, "bold"), width=6, anchor="w")
            price = tk.Label(row, text="获取中", bg=BG, fg=INK, font=("Consolas", 12), width=14, anchor="e")
            change = tk.Label(row, text="--", bg=BG, fg=FLAT, font=("Consolas", 11), width=8, anchor="w")
            name.pack(side="left")
            price.pack(side="left", padx=(8, 8))
            change.pack(side="left")
            self.row_labels[symbol] = (price, change)
            for widget in (row, name, price, change):
                self._bind_drag(widget)
                widget.bind("<Button-3>", self._popup)
                widget.bind("<Double-Button-1>", lambda _event: self.refresh_now())
        self.root.update_idletasks()
        self._keep_on_screen()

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
        symbols = self.symbols()
        if not symbols:
            return
        try:
            quotes = fetch_quotes(symbols)
        except (urllib.error.URLError, TimeoutError, KeyError, IndexError, ValueError, json.JSONDecodeError):
            self._post(self._show_error)
            return
        stamp = datetime.now().strftime("%H:%M")
        self._post(lambda: self._show_quotes(quotes, stamp))

    def _post(self, callback) -> None:
        if self._stop.is_set():
            return
        try:
            self.root.after(0, callback)
        except tk.TclError:
            pass

    def _show_quotes(self, quotes: list[tuple[str, Decimal | None, Decimal | None]], stamp: str) -> None:
        if self._stop.is_set():
            return
        self.clock_label.configure(text=stamp, fg=MUTED)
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

    def _show_error(self) -> None:
        if self._stop.is_set():
            return
        self.clock_label.configure(text="中断", fg=UP)
        for price_label, _change_label in self.row_labels.values():
            if price_label.cget("text") == "获取中":
                price_label.configure(text="暂无价格", fg=MUTED)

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
        except (urllib.error.URLError, TimeoutError, KeyError, ValueError, json.JSONDecodeError):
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
