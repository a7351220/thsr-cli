#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = [
#     "curl_cffi>=0.7.0",
#     "beautifulsoup4>=4.12.0",
#     "onnxruntime>=1.16.0",
#     "Pillow>=10.0.0",
#     "numpy>=1.24.0",
# ]
# ///
"""
THSR-CLI — 台灣高鐵搶票工具

功能：
  book     立即訂票（或定時 00:00 搶票）
  monitor  持續監控退票並自動搶票

用法：
  python thsr.py book --from 台北 --to 左營 --date 2026/04/23 --time 08:00 --id A123456789 --phone 0912345678 --email you@example.com
  python thsr.py monitor --from 台北 --to 左營 --date 2026/04/23 --time-range 07:00-10:00 --id A123456789 --phone 0912345678 --email you@example.com
"""

import argparse
import subprocess
from email.utils import parsedate_to_datetime
from itertools import cycle
import json
import os
import random
import sys
import time
import html
import re
import threading
import tempfile
from contextlib import contextmanager
from enum import Enum
from queue import Queue
from urllib.parse import urljoin, urlsplit
from datetime import datetime, timedelta, timezone
from typing import Optional

from curl_cffi import requests
from bs4 import BeautifulSoup

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

BASE_URL = "https://irs.thsrc.com.tw"
BOOKING_PAGE = f"{BASE_URL}/IMINT/?locale=tw"
SUBMIT_FORM = f"{BASE_URL}/IMINT/;jsessionid={{}}?wicket:interface=:0:BookingS1Form::IFormSubmitListener"
CONFIRM_TRAIN = f"{BASE_URL}/IMINT/?wicket:interface=:1:BookingS2Form::IFormSubmitListener"
CONFIRM_TICKET = f"{BASE_URL}/IMINT/?wicket:interface=:2:BookingS3Form::IFormSubmitListener"

TW_TZ = timezone(timedelta(hours=8))

STATIONS = {
    "南港": 1, "台北": 2, "板橋": 3, "桃園": 4,
    "新竹": 5, "苗栗": 6, "台中": 7, "彰化": 8,
    "雲林": 9, "嘉義": 10, "台南": 11, "左營": 12,
}
STATION_NAMES = {v: k for k, v in STATIONS.items()}

# 高鐵時刻表 value 對照 (index → form value)
TIME_TABLE = [
    ("00:01", "1201A"), ("00:30", "1230A"),
    ("06:00", "600A"),  ("06:30", "630A"),
    ("07:00", "700A"),  ("07:30", "730A"),
    ("08:00", "800A"),  ("08:30", "830A"),
    ("09:00", "900A"),  ("09:30", "930A"),
    ("10:00", "1000A"), ("10:30", "1030A"),
    ("11:00", "1100A"), ("11:30", "1130A"),
    ("12:00", "1200N"), ("12:30", "1230P"),
    ("13:00", "100P"),  ("13:30", "130P"),
    ("14:00", "200P"),  ("14:30", "230P"),
    ("15:00", "300P"),  ("15:30", "330P"),
    ("16:00", "400P"),  ("16:30", "430P"),
    ("17:00", "500P"),  ("17:30", "530P"),
    ("18:00", "600P"),  ("18:30", "630P"),
    ("19:00", "700P"),  ("19:30", "730P"),
    ("20:00", "800P"),  ("20:30", "830P"),
    ("21:00", "900P"),  ("21:30", "930P"),
    ("22:00", "1000P"), ("22:30", "1030P"),
    ("23:00", "1100P"), ("23:30", "1130P"),
]


def _time_form_value(hhmm: str) -> str:
    """將 HH:MM 轉成高鐵 form value，取最近的半小時"""
    h, m = map(int, hhmm.split(":"))
    target = h * 60 + m
    best, best_diff = TIME_TABLE[0][1], 9999
    for display, val in TIME_TABLE:
        th, tm = map(int, display.split(":"))
        diff = abs((th * 60 + tm) - target)
        if diff < best_diff:
            best, best_diff = val, diff
    return best


def _time_to_minutes(hhmm: str) -> int:
    h, m = map(int, hhmm.split(":"))
    return h * 60 + m


# ---------------------------------------------------------------------------
# Config（個人資料存檔）
# ---------------------------------------------------------------------------

HISTORY_PATH = os.path.expanduser("~/.thsr-cli-history.json")
CONFIG_PATH = os.path.expanduser("~/.thsr-cli.json")


def _load_config() -> dict:
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "r") as f:
            return json.load(f)
    return {}


def _save_config(cfg: dict):
    _write_json(CONFIG_PATH, cfg)


def _write_json(path, cfg):
    with tempfile.NamedTemporaryFile("w", dir=os.path.dirname(path), delete=False) as f:
        try:
            os.fchmod(f.fileno(), 0o600)
            json.dump(cfg, f, ensure_ascii=False, indent=2)
            f.close()
            os.replace(f.name, path)
        finally:
            if os.path.exists(f.name):
                os.unlink(f.name)


def _history(record=None, clear=False):
    # 鎖定獨立檔案，避免原子替換後另一個程序鎖到不同 inode。
    import fcntl
    with open(HISTORY_PATH + ".lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if clear:
            _write_json(HISTORY_PATH, [])
            return []
        try:
            with open(HISTORY_PATH, encoding="utf-8") as f:
                rows = json.load(f)
        except FileNotFoundError:
            rows = []
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            raise ValueError("訂票紀錄格式錯誤")
        if record is not None:
            rows.append(record)
            _write_json(HISTORY_PATH, rows)
        return rows


def _desktop_notify(detail):
    if sys.platform == "darwin":
        script = "on run argv\ndisplay notification (item 2 of argv) with title (item 1 of argv)\nend run"
        subprocess.run(["osascript", "-e", script, "--", "高鐵訂票成功", detail],
                       timeout=3, check=True, capture_output=True)


def cmd_config(args):
    """設定或顯示個人資料"""
    cfg = _load_config()
    if args.config_action == "set":
        if args.id:
            cfg["id"] = args.id
        if args.phone:
            cfg["phone"] = args.phone
        if args.email:
            cfg["email"] = args.email
        _save_config(cfg)
        print("已儲存個人資料到 ~/.thsr-cli.json")
        _show_config(cfg)
    elif args.config_action == "show":
        if not cfg:
            print("尚未設定，請先執行: thsr.py config set --id XXX --phone XXX --email XXX")
        else:
            _show_config(cfg)
    elif args.config_action == "clear":
        if os.path.exists(CONFIG_PATH):
            os.remove(CONFIG_PATH)
        print("已清除個人資料")


def _show_config(cfg: dict):
    pid = cfg.get("id", "")
    phone = cfg.get("phone", "")
    email = cfg.get("email", "")
    for label, value, keep in (("身分證", pid, 2), ("手機", phone, 3), ("Email", email, 0)):
        masked = "****" + (value[-keep:] if keep and len(value) > keep else "")
        print(f"  {label}: {masked if value else '(未設定)'}")


# ---------------------------------------------------------------------------
# 互動選單
# ---------------------------------------------------------------------------

STATION_LIST = list(STATIONS.keys())


def _interactive_select(prompt: str, options: list, allow_custom: bool = False) -> str:
    """顯示選單讓使用者選"""
    print(f"\n{prompt}")
    for i, opt in enumerate(options, 1):
        print(f"  {i:2d}) {opt}")
    if allow_custom:
        print(f"  或直接輸入自訂值")
    while True:
        raw = input("\n> ").strip()
        if raw.isdigit():
            idx = int(raw)
            if 1 <= idx <= len(options):
                return options[idx - 1]
        elif allow_custom and raw:
            return raw
        print("  輸入無效，請重新選擇")


def _interactive_book_or_monitor(mode: str, args):
    """互動模式：依序選擇出發站、到達站、日期、時間"""
    cfg = vars(args)

    print(f"\n{'='*40}")
    print(f"  高鐵{'訂票' if mode == 'book' else '監控搶票'}")
    print(f"{'='*40}")

    # 出發站
    from_station = _interactive_select("出發站：", STATION_LIST)

    # 到達站（排除出發站）
    to_options = [s for s in STATION_LIST if s != from_station]
    to_station = _interactive_select("到達站：", to_options)

    # 日期
    from datetime import datetime, timedelta
    today = datetime.now(TW_TZ)
    date_options = []
    for i in range(29):
        d = today + timedelta(days=i)
        weekday = "一二三四五六日"[d.weekday()]
        date_options.append(f"{d.strftime('%Y/%m/%d')} ({weekday})")
    date_str = _interactive_select("搭車日期：", date_options[:14], allow_custom=True)
    # 取出純日期
    date_val = date_str.split(" ")[0] if " " in date_str else date_str.replace("-", "/")

    # 時間
    if args.time_range:
        time_range = args.time_range
        time_val = time_range.split("-")[0]
    elif mode == "monitor":
        time_ranges = [
            "06:00-09:00  (早上)",
            "09:00-12:00  (上午)",
            "06:00-12:00  (整個早上)",
            "12:00-15:00  (下午前段)",
            "15:00-18:00  (下午後段)",
            "12:00-18:00  (整個下午)",
            "18:00-22:00  (晚上)",
            "06:00-22:00  (整天)",
        ]
        time_sel = _interactive_select("時間範圍：", time_ranges, allow_custom=True)
        time_range = time_sel.split("  ")[0].strip() if "  " in time_sel else time_sel.strip()
        time_val = time_range.split("-")[0]
    else:
        time_options = [
            "06:00", "06:30", "07:00", "07:30", "08:00", "08:30",
            "09:00", "09:30", "10:00", "10:30", "11:00", "11:30",
            "12:00", "13:00", "14:00", "15:00", "16:00", "17:00",
            "18:00", "19:00", "20:00", "21:00",
        ]
        time_val = _interactive_select("出發時間：", time_options, allow_custom=True)
        time_range = None

    # 票數
    adult_str = input("\n成人票數 (預設 1): ").strip()
    adult = int(adult_str or "1") if not adult_str or adult_str.isdecimal() else 0

    # 座位
    seat_sel = _interactive_select("座位偏好：", ["不指定", "靠窗", "走道"])
    seat = {"不指定": "any", "靠窗": "window", "走道": "aisle"}[seat_sel]

    # 個資（從 config 帶入）
    pid = cfg.get("id", "")
    phone = cfg.get("phone", "")
    email = cfg.get("email", "")
    if pid:
        masked = pid[:3] + "****" + pid[-2:]
        use = input(f"\n使用已儲存的個資？({masked}) [Y/n]: ").strip()
        if use.lower() == "n":
            pid = input("身分證字號: ").strip()
            phone = input("手機號碼: ").strip()
            email = input("Email: ").strip()
    else:
        pid = input("\n身分證字號: ").strip()
        phone = input("手機號碼: ").strip()
        email = input("Email: ").strip()
        save = input("儲存個資方便下次使用？[Y/n]: ").strip()
        if save.lower() != "n":
            _save_config({"id": pid, "phone": phone, "email": email})
            print("已儲存到 ~/.thsr-cli.json")

    # book 模式：是否等 00:00 搶票
    wait_midnight = False
    concurrent = 3
    if mode == "book":
        wait_sel = _interactive_select("搶票策略：", [
            "直接訂票（現在就訂）",
            "等 00:00 開賣搶票（並發模式）",
        ])
        if "00:00" in wait_sel:
            wait_midnight = True
            conc_str = input("並發 session 數 (預設 3): ").strip()
            concurrent = int(conc_str) if conc_str.isdigit() and int(conc_str) > 0 else 3

    # 確認
    print(f"\n{'─'*40}")
    print(f"  {from_station} → {to_station}")
    print(f"  日期: {date_val}")
    print(f"  時間: {time_range or time_val}")
    print(f"  票數: 成人 x{adult}、孩童 x{args.child}、愛心 x{args.disabled}、敬老 x{args.senior}、學生 x{args.student}")
    if args.cabin == "business":
        print("  車廂: 商務")
    if args.train_no:
        print(f"  車次: {args.train_no}")
    print(f"  座位: {seat_sel}")
    if wait_midnight:
        print(f"  策略: 等 00:00 搶票 ({concurrent} 並發)")
    elif mode == "monitor":
        print(f"  策略: 持續監控退票")
    print(f"{'─'*40}")
    confirm = input("確認開始？[Y/n]: ").strip()
    if confirm.lower() == "n":
        print("已取消")
        return

    args.command = mode
    args.from_station, args.to_station = from_station, to_station
    args.date, args.time, args.time_range = date_val, time_val, time_range
    args.adult, args.seat = adult, seat
    args.id, args.phone, args.email = pid, phone, email
    args.wait, args.concurrent, args.retry = wait_midnight, concurrent, 10 if wait_midnight else 5
    return _run(args)


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------

BROWSER_IMPERSONATE = "chrome"


def _debug(verbose, message, exc=None):
    if verbose:
        # 例外原文可能含網址、權杖或乘客資料。
        if exc is not None:
            reason = "逾時" if isinstance(exc, TimeoutError) else "操作失敗"
            message += f" {type(exc).__name__}: {reason}"
        try:
            _log("[除錯] " + message)
        except OSError:
            pass


def _http(verbose, stage, method, *args, **kwargs):
    start = time.perf_counter()
    try:
        response = method(*args, **kwargs)
    except Exception as exc:
        _debug(verbose, f"{stage} {(time.perf_counter()-start)*1000:.1f} ms", exc)
        raise
    _debug(verbose, f"{stage} HTTP {getattr(response, 'status_code', '?')} {(time.perf_counter()-start)*1000:.1f} ms")
    return response



def _new_session(impersonate=BROWSER_IMPERSONATE) -> requests.Session:
    """建立模擬 Chrome TLS 指紋的 session"""
    s = requests.Session(impersonate=impersonate)
    s.headers.update({
        "Accept-Language": "zh-TW,zh;q=0.9,en-US;q=0.8,en;q=0.7",
        "Referer": BOOKING_PAGE,
    })
    return s


@contextmanager
def _owned_session(impersonate=BROWSER_IMPERSONATE, verbose=False):
    profile = impersonate if re.fullmatch(r"(chrome|edge|firefox|safari|tor)[0-9a-z_]{0,12}", impersonate) else "自訂"
    _debug(verbose, f"TLS: {profile}")
    session = _new_session() if impersonate == BROWSER_IMPERSONATE else _new_session(impersonate)
    try:
        yield session
    finally:
        try:
            session.close()
        except Exception:
            _log("關閉連線失敗")


def _server_offset(session, clock=time, verbose=False):
    for method in ("head", "get"):
        try:
            start = clock.time()
            response = _http(verbose, "校時", getattr(session, method), BOOKING_PAGE, timeout=3)
            end = clock.time()
            date = response.headers.get("Date")
            if date:
                parsed = parsedate_to_datetime(date)
                return parsed.timestamp() - (start + end) / 2 if parsed.tzinfo else 0.0
        except Exception as exc:
            _debug(verbose, "校時失敗，使用本機時間", exc)
            break
    return 0.0


def _parse_errors(soup: BeautifulSoup) -> Optional[str]:
    errs = [e.get_text(strip=True) for e in soup.select("span.feedbackPanelERROR")]
    return "\n".join(errs) if errs else None


# ---------------------------------------------------------------------------
# CAPTCHA
# ---------------------------------------------------------------------------

_onnx_session = None
_onnx_lock = threading.Lock()
_input_name = None

_CAPTCHA_CHARS = list("23456789CDFGHKMNPRTVWYZ")
ONNX_MODEL_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ocr", "thsr_captcha.onnx")


def _get_onnx_session():
    """載入 ONNX 驗證碼辨識模型"""
    global _onnx_session, _input_name
    with _onnx_lock:
        if _onnx_session is None:
            try:
                import numpy as np
                import onnxruntime as ort
                session = ort.InferenceSession(ONNX_MODEL_PATH)
                name = session.get_inputs()[0].name
                session.run(None, {name: np.zeros((1, 160, 50, 1), dtype=np.float32)})
                _input_name = name
                _onnx_session = session
            except Exception:
                _log("模型載入失敗")
        return _onnx_session


def _preprocess_captcha_for_model(img_bytes: bytes) -> Optional[str]:
    return _preprocess_captcha_with_confidence(img_bytes)[0]


def _preprocess_captcha_with_confidence(img_bytes: bytes) -> tuple[Optional[str], float]:
    import io
    import numpy as np
    from PIL import Image, ImageFilter, ImageEnhance

    session = _get_onnx_session()
    if session is None:
        return None, 0.0

    try:
        # 前處理（balanced mode）
        img = Image.open(io.BytesIO(img_bytes)).convert("RGB")
        w, h = img.size
        scale = min(160 / w, 50 / h)
        new_w, new_h = int(w * scale), int(h * scale)
        resized = img.resize((new_w, new_h), Image.Resampling.LANCZOS)
        canvas = Image.new("RGB", (160, 50), (255, 255, 255))
        canvas.paste(resized, ((160 - new_w) // 2, (50 - new_h) // 2))

        denoised = canvas.filter(ImageFilter.MedianFilter(size=3))
        contrast = ImageEnhance.Contrast(denoised).enhance(1.5)
        bright = ImageEnhance.Brightness(contrast).enhance(1.1)
        sharp = bright.filter(ImageFilter.UnsharpMask(radius=1, percent=120, threshold=5))

        # 轉成 numpy: 灰階 → float32 → resize → transpose
        gray = np.array(sharp.convert("L"), dtype=np.float32) / 255.0  # (50, 160)
        gray = gray[np.newaxis, :, :, np.newaxis]  # (1, 50, 160, 1)
        img_np = gray.transpose(0, 2, 1, 3)  # (1, 160, 50, 1)

        # ONNX 推論
        pred = session.run(None, {_input_name: img_np})[0]  # (1, 40, 25)

        # CTC greedy decode
        best = np.argmax(pred[0], axis=-1)  # (40,)
        chars, peaks = [], []
        prev = -1
        for i, b in enumerate(best):
            if 1 <= b <= len(_CAPTCHA_CHARS):
                prob = float(pred[0, i, b])
                if b != prev:
                    chars.append(_CAPTCHA_CHARS[b - 1])
                    peaks.append(prob)
                else:
                    peaks[-1] = max(peaks[-1], prob)
            prev = b
        if len(chars) == 4 and all(0 <= p <= 1 for p in peaks):
            return "".join(chars), min(peaks)
    except Exception as exc:
        _log(f"模型辨識錯誤: {type(exc).__name__}")
    return None, 0.0


class _OCRRun:
    def __init__(self):
        self.failures = 0
        self.lock = threading.Lock()

    def solve(self, data, manual=False):
        return self.decode(data, manual)[0]

    def decode(self, data, manual=False):
        if manual:
            return _manual_captcha(data), 1.0
        result, confidence = _preprocess_captcha_with_confidence(data)
        with self.lock:
            self.failures = 0 if result else self.failures + 1
            fallback = self.failures >= 5
        if fallback and sys.stdin and sys.stdin.isatty():
            return _manual_captcha(data), 1.0
        return result, confidence


_prompt_lock = threading.Lock()


def _manual_captcha(img_bytes):
    if not sys.stdin or not sys.stdin.isatty():
        _log("手動輸入驗證碼需要互動終端")
        return None
    with _prompt_lock, tempfile.NamedTemporaryFile(suffix=".jpg") as f:
        f.write(img_bytes)
        f.flush()
        if sys.platform == "darwin":
            try:
                subprocess.Popen(["open", f.name], stderr=subprocess.DEVNULL)
            except OSError:
                pass
        print(f"  驗證碼圖片: {f.name}")
        try:
            return input("  請輸入驗證碼：").strip()
        except EOFError:
            return None


def _notify(msg, webhook_url="", telegram_token="", telegram_chat_id="", verbose=False):
    destinations = []
    if webhook_url:
        host = urlsplit(webhook_url).hostname or ""
        key = "content" if host in ("discord.com", "discordapp.com") or host.endswith(".discord.com") else "text"
        destinations.append((webhook_url, {key: msg}))
    if telegram_token and telegram_chat_id:
        destinations.append((f"https://api.telegram.org/bot{telegram_token}/sendMessage",
                             {"chat_id": telegram_chat_id, "text": msg}))
    for url, payload in destinations:
        try:
            _http(verbose, "通知", requests.post, url, json=payload, timeout=5).raise_for_status()
        except Exception as exc:
            _debug(verbose, "通知", exc)
            _log("通知傳送失敗，請檢查通知設定")


def _report(result, desktop_notify=True, **notify):
    _log(f"訂票成功! {result.detail}")
    _beep()
    if desktop_notify:
        try:
            _desktop_notify(result.detail)
        except Exception:
            _log("桌面通知失敗")
    try:
        _notify(f"高鐵訂票成功!\n{result.detail}", **notify)
    except Exception:
        _log("通知設定錯誤")


def _line_warning():
    _log("--line-token 已停用：LINE Notify 已於 2025-03-31 結束服務，請改用 Webhook 或 Telegram")


def _log(msg: str):
    now = datetime.now(TW_TZ).strftime("%m/%d %H:%M:%S")
    print(f"[{now}] {msg}", flush=True)


# ---------------------------------------------------------------------------
# Core booking flow
# ---------------------------------------------------------------------------

_INERT = re.compile(r"<(?:!--.*?-->|[sS](?i:cript\b[^>]*>.*?</script\s*>))", re.S)
_ATTR = re.compile(r"""([:\w.-]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?""")
_TRAIN = re.compile(_INERT.pattern + r"""|<label\b[^>]*\bclass\s*=\s*["']result-item["'][^>]*>\s*<input\b([^>]*)>""", re.S)
_TRAIN_FIELDS = re.compile(
    r'\s*type="radio"\s+querycode="([^"]*)"\s+querydeparture="([^"]*)"\s+'
    r'queryarrival="([^"]*)"\s+queryestimatedtime="([^"]*)"\s+value="([^"]*)"\s*/?'
)
_SPAN = re.compile(r"<span\b[^>]*>([^<]*)</span\s*>")
_OPTION = re.compile(r"<option\b([^>]*)>")


def _attrs(tag):
    pairs = _ATTR.findall(tag)
    attrs = {k: a or b or c for k, a, b, c in pairs}
    if len(pairs) != len(attrs):
        raise ValueError
    if "&" in tag:
        return {k: html.unescape(v) for k, v in attrs.items()}
    return attrs


def _tag(page, marker, name, key="id"):
    pos = page.index(marker)
    start = page.rindex("<", 0, pos)
    end = page.index(">", pos)
    tag = page[start:end]
    attrs = _attrs(tag[len(name)+1:])
    if not tag.startswith("<" + name + " ") or attrs.get(key) != marker:
        raise ValueError
    return attrs, end + 1


def _soup_page(page, stage):
    soup = BeautifulSoup(page, "html.parser")
    error = _parse_errors(soup)
    if error:
        return error, None
    if stage == 1:
        img = soup.select_one("#BookingS1Form_homeCaptcha_passCode")
        method = soup.select_one("input[name=bookingMethod][checked]")
        trip = soup.select_one("#BookingS1Form_tripCon_typesoftrip option[selected]")
        if not img or not img.get("src"):
            return "找不到驗證碼元素", None
        return None, (img["src"], method.get("value", "1") if method else "1",
                      trip.get("value", "0") if trip else "0")
    if stage == 2:
        return None, _parse_trains(soup)
    if stage == 3:
        radio = soup.select_one("#memberSystemRadio3")
        if not radio and not soup.select_one("form[id^=BookingS3Form]"):
            return "找不到確認表單", None
        return None, radio.get("value", "0") if radio else "0"
    codes = soup.select("p.pnr-code span")
    price = soup.select_one("#setTrainTotalPriceValue")
    return None, (codes[0].get_text(strip=True) if len(codes) == 1 else "",
                  price.get_text(strip=True) if price else "?")


def _page(page, stage):
    """只走已知版型；其他交給 HTML parser。"""
    try:
        has_error = "feedbackPanelERROR" in page
        if stage != 2 or has_error:
            page = _INERT.sub("", page)
        if has_error:
            _, end = _tag(page, "feedbackPanelERROR", "span", "class")
            msg, tail = page[end:].split("</span>", 1)
            if "<" in msg or "feedbackPanelERROR" in tail or not msg.strip():
                raise ValueError
            return html.unescape(msg).strip(), None
        if stage == 1:
            img, _ = _tag(page, "BookingS1Form_homeCaptcha_passCode", "img")
            method, _ = _tag(page, "bookingMethod", "input", "name")
            _, start = _tag(page, "BookingS1Form_tripCon_typesoftrip", "select")
            opts = page[start:page.index("</select>", start)]
            selected = [a for a in map(_attrs, _OPTION.findall(opts)) if "selected" in a]
            if "checked" not in method or len(selected) != 1 or not img["src"]:
                raise ValueError
            return None, (img["src"], method["value"], selected[0]["value"])
        if stage == 2:
            count = page.count("result-item")
            if not count:
                raise ValueError
            rows = []
            for tag in _TRAIN.findall(page):
                if not tag:
                    continue
                fields = _TRAIN_FIELDS.fullmatch(tag) if "&" not in tag else None
                if fields:
                    rows.append(dict(zip(("id", "depart", "arrive", "travel_time", "form_value"), fields.groups())))
                    continue
                a = _attrs(tag)
                rows.append({"id": a["querycode"], "depart": a["querydeparture"],
                             "arrive": a["queryarrival"], "travel_time": a["queryestimatedtime"],
                             "form_value": a["value"]})
            if len(rows) != count:
                raise ValueError
            return None, rows
        if stage == 3:
            if page.count("memberSystemRadio3") != 1:
                raise ValueError
            tag, _ = _tag(page, "memberSystemRadio3", "input")
            return None, tag["value"]
        if page.count("pnr-code") != 1:
            raise ValueError
        _, start = _tag(page, "pnr-code", "p", "class")
        match = _SPAN.fullmatch(page[start:page.index("</p>", start)].strip())
        _, pos = _tag(page, "setTrainTotalPriceValue", "span")
        price = page[pos:page.index("</span>", pos)]
        if not match or "<" in price:
            raise ValueError
        return None, (html.unescape(match[1]).strip(), html.unescape(price).strip())
    except (ValueError, KeyError):
        return _soup_page(page, stage)


class Outcome(str, Enum):
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    UNKNOWN = "UNKNOWN"


class BookingResult:
    def __init__(self, success: bool, pnr: str = "", detail: str = "", error: str = "", *, unknown=False):
        self.outcome = Outcome.UNKNOWN if unknown else Outcome.SUCCESS if success else Outcome.FAILED
        self.success = success
        self.pnr = pnr
        self.detail = detail
        self.error = error


def _target(date, override=None):
    if override:
        try:
            return datetime.strptime(override, "%Y/%m/%d %H:%M:%S").replace(tzinfo=TW_TZ)
        except ValueError:
            raise ValueError("開賣時間格式錯誤") from None
    return datetime.strptime(date, "%Y/%m/%d").replace(tzinfo=TW_TZ) - timedelta(days=28)


def _wait_until(deadline, clock):
    while (left := deadline - clock.perf_counter()) > 0:
        clock.sleep(min(30, left if left < 0.01 else left - 0.005))


def rush_book(
    from_station: int, to_station: int, date: str, time_val: str,
    adult: int, personal_id: str, phone: str, email: str,
    seat_prefer: int = 0, concurrent: int = 3, max_retry: int = 10,
    line_token: str = "", *, target_time=None, prewarm_seconds=8, clock=time,
    manual=False, webhook_url="", telegram_token="", telegram_chat_id="",
    sync_clock=True, sync_session=None, desktop_notify=True, verbose=False,
    impersonate=BROWSER_IMPERSONATE, min_captcha_confidence=0.5, train_filter_range=None,
    train_no=None, cabin="standard", child=0, disabled=0, senior=0, student=0,
):
    if line_token:
        _line_warning()
    _ticket_counts(adult, child, disabled, senior, student)
    _train_ids(train_no)
    if not manual:
        _get_onnx_session()
    deadline = clock.perf_counter()
    if isinstance(target_time, str):
        target_time = _target(date, target_time)
    if target_time:
        offset = 0.0
        if sync_clock:
            try:
                if sync_session is not None:
                    offset = _server_offset(sync_session, clock, verbose)
                else:
                    with _owned_session(impersonate, verbose) as probe:
                        offset = _server_offset(probe, clock, verbose)
            except Exception as exc:
                _debug(verbose, "校時連線失敗", exc)
        _debug(verbose, f"時鐘偏移 {offset:+.3f} s")
        deadline = clock.perf_counter() + (target_time.timestamp() - clock.time() - offset)
        _log(f"開賣時間: {target_time:%Y/%m/%d %H:%M:%S}")
        _wait_until(deadline - prewarm_seconds, clock)

    gate = threading.Event()
    claimed = threading.Event()
    lock = threading.Lock()
    results = Queue()
    ocr = _OCRRun()

    def claim():
        with lock:
            if claimed.is_set():
                return False
            claimed.set()
            return True

    def worker():
        result = BookingResult(False, error="已取消")
        try:
            if not claimed.is_set():
                result = book_once(from_station, to_station, date, time_val, adult,
                                   personal_id, phone, email, not manual, seat_prefer,
                                   train_filter_range, ocr=ocr, gate=gate, claim=claim, cancelled=claimed,
                                   train_no=train_no, cabin=cabin, child=child, disabled=disabled,
                                   senior=senior, student=student, verbose=verbose, impersonate=impersonate,
                                   min_captcha_confidence=min_captcha_confidence)
        except Exception:
            result = BookingResult(False, error="工作執行失敗")
        finally:
            results.put(result)

    count = 1 if manual else concurrent
    for attempt in range(max_retry):
        _log(f"第 {attempt+1}/{max_retry} 輪：預熱 {count} 個 session")
        try:
            for _ in range(count):
                threading.Thread(target=worker).start()
            _wait_until(deadline, clock)
        except BaseException:
            claimed.set()
            raise
        finally:
            gate.set()
        for _ in range(count):
            try:
                result = results.get()
            except KeyboardInterrupt:
                claimed.set()
                raise
            if result.success:
                _report(result, verbose=verbose, desktop_notify=desktop_notify, webhook_url=webhook_url, telegram_token=telegram_token,
                        telegram_chat_id=telegram_chat_id)
                return result
            if result.outcome == Outcome.UNKNOWN:
                _log(result.error)
                return result
        if claimed.is_set():
            break
        if attempt + 1 < max_retry:
            clock.sleep(1)
    _log("所有輪次都失敗了")
    return None


def _ticket_counts(adult, child, disabled, senior, student):
    counts = (adult, child, disabled, senior, student)
    if not all(isinstance(n, int) and n >= 0 for n in counts) or not 1 <= sum(counts) <= 10:
        raise ValueError("各票種不得為負數，總票數須為 1–10 張")
    return counts


def _train_ids(train_no):
    if train_no is None:
        return None
    numbers = [n.strip() for n in train_no.split(",")]
    if not all(re.fullmatch("[0-9]+", n) for n in numbers):
        raise ValueError("車次須為逗號分隔的數字")
    return {n.lstrip("0") or "0" for n in numbers}


def book_once(
    from_station: int,
    to_station: int,
    date: str,
    time_val: str,
    adult: int,
    personal_id: str,
    phone: str,
    email: str,
    auto_captcha: bool = True,
    seat_prefer: int = 0,
    train_filter_range: tuple = None,  # (min_minutes, max_minutes) for monitor mode
    *, ocr=None, gate=None, claim=None, cancelled=None, poll_at=None, clock=time, ttl=20,
    train_no=None, cabin="standard", child=0, disabled=0, senior=0, student=0,
    min_captcha_confidence=0.5, impersonate=BROWSER_IMPERSONATE, verbose=False,
) -> BookingResult:
    counts = _ticket_counts(adult, child, disabled, senior, student)
    train_ids = _train_ids(train_no)
    if cabin not in ("standard", "business") or not 0 <= min_captcha_confidence <= 1:
        raise ValueError("車廂或驗證碼信心門檻錯誤")
    ocr = ocr or _OCRRun()
    with _owned_session(impersonate, verbose) as session:
        def stopped():
            return cancelled is not None and cancelled.is_set()

        created = clock.perf_counter()
        try:
            for _ in range(3):
                if stopped():
                    return BookingResult(False, error="已取消")
                r = _http(verbose, "首頁", session.get, BOOKING_PAGE, timeout=30)
                r.raise_for_status()
                jsession = session.cookies.get("JSESSIONID")
                if not jsession:
                    return BookingResult(False, error="無法取得 session")
                err, fields = _page(r.text, 1)
                if err or stopped():
                    return BookingResult(False, error="首頁驗證失敗" if err else "已取消")
                src, search_by, trip_type = fields
                img = _http(verbose, "驗證碼", session.get, BASE_URL + src, timeout=15)
                img.raise_for_status()
                if stopped():
                    return BookingResult(False, error="已取消")
                start = time.perf_counter()
                captcha, confidence = ocr.decode(img.content, manual=not auto_captcha)
                if auto_captcha:
                    _debug(verbose, f"OCR 信心 {confidence:.3f} {(time.perf_counter()-start)*1000:.1f} ms")
                if not captcha:
                    return BookingResult(False, error="驗證碼辨識失敗")
                if not auto_captcha or confidence >= min_captcha_confidence:
                    break
            else:
                return BookingResult(False, error="驗證碼信心不足")
            if gate is not None:
                gate.wait()
            if poll_at is not None:
                _wait_until(poll_at, clock)
                if clock.perf_counter() - created > ttl:
                    return BookingResult(False, error="預熱已過期")
            if stopped():
                return BookingResult(False, error="已取消")
            result = _transaction(session, jsession, search_by, trip_type, captcha,
                                  from_station, to_station, date, time_val, adult, personal_id,
                                  phone, email, seat_prefer, train_filter_range, stopped, claim,
                                  counts=counts, cabin=cabin, train_ids=train_ids, verbose=verbose)
        except Exception as exc:
            _debug(verbose, "連線或解析", exc)
            return BookingResult(False, error="連線或頁面解析失敗")
    for private in (personal_id, phone, email, jsession):
        if isinstance(private, str) and private:
            result.error = result.error.replace(private, "****")
            result.detail = result.detail.replace(private, "****")
    if result.success:
        try:
            _history(dict(timestamp=datetime.now(TW_TZ).isoformat(timespec="seconds"),
                          pnr=result.pnr, detail=result.detail, date=date,
                          route=f"{STATION_NAMES[from_station]}→{STATION_NAMES[to_station]}"))
        except Exception as exc:
            _debug(verbose, "寫入紀錄", exc)
            _log("訂票成功，但無法儲存紀錄")
    return result


def _transaction(session, jsession, search_by, trip_type, captcha,
                 from_station, to_station, date, time_val, adult, personal_id,
                 phone, email, seat_prefer, train_filter_range, stopped, claim,
                 *, counts=None, cabin="standard", train_ids=None, verbose=False):
    counts = counts or (adult, 0, 0, 0, 0)
    payload = {
        "selectStartStation": str(from_station),
        "selectDestinationStation": str(to_station),
        "bookingMethod": search_by,
        "tripCon:typesoftrip": trip_type,
        "toTimeInputField": date,
        "toTimeTable": time_val,
        "homeCaptcha:securityCode": captcha,
        "seatCon:seatRadioGroup": str(seat_prefer),
        "BookingS1Form:hf:0": "",
        "trainCon:trainRadioGroup": "1" if cabin == "business" else "0",
    }
    for i, (amount, code) in enumerate(zip(counts, "FHWEP")):
        payload[f"ticketPanel:rows:{i}:ticketAmount"] = f"{amount}{code}"

    try:
        r = _http(verbose, "查詢", session.post,
            SUBMIT_FORM.format(jsession),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            data=payload,
            timeout=30,
        )
        r.raise_for_status()
    except Exception as exc:
        _debug(verbose, "查詢失敗", exc)
        return BookingResult(False, error="表單送出失敗")

    err, trains = _page(r.text, 2)
    if err or stopped():
        return BookingResult(False, error=err or "已取消")
    if any(not all(t[k] for k in ("id", "depart", "arrive", "form_value"))
           or not re.fullmatch(r"(?:[01]?\d|2[0-3]):[0-5]\d", t["depart"]) for t in trains):
        return BookingResult(False, error="班次資料不完整")
    if train_ids is not None:
        trains = [t for t in trains if (t["id"].lstrip("0") or "0") in train_ids]
    if not trains:
        return BookingResult(False, error="查無可用班次")

    # 選擇班次：如果有時間範圍過濾，只選範圍內的
    selected = None
    if train_filter_range:
        min_m, max_m = train_filter_range
        for t in trains:
            dep_m = _time_to_minutes(t["depart"])
            if min_m <= dep_m <= max_m:
                selected = t
                break
        if not selected:
            return BookingResult(False, error="時間範圍內無班次")
    else:
        selected = trains[0]

    if not re.fullmatch(r"[0-9]{1,6}", selected["id"]) or not re.fullmatch(r"\d{1,2}:\d{2}", selected["arrive"]):
        return BookingResult(False, error="班次資料格式錯誤")
    _log(f"選擇班次: {selected['id']} {selected['depart']}→{selected['arrive']}")

    train_payload = {
        "TrainQueryDataViewPanel:TrainGroup": selected["form_value"],
        "BookingS2Form:hf:0": "",
    }
    try:
        r = _http(verbose, "選車", session.post,
            CONFIRM_TRAIN,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            data=train_payload,
            timeout=30,
        )
        r.raise_for_status()
    except Exception as exc:
        _debug(verbose, "選車失敗", exc)
        return BookingResult(False, error="選擇班次失敗")

    err, member_radio = _page(r.text, 3)
    if err or stopped():
        return BookingResult(False, error=err or "已取消")

    confirm_payload = {
        "dummyId": personal_id,
        "dummyPhone": phone,
        "email": email,
        "agree": "on",
        "idInputRadio": "0",
        "diffOver": "1",
        "TicketMemberSystemInputPanel:TakerMemberSystemDataView:memberSystemRadioGroup": member_radio,
        "BookingS3FormSP:hf:0": "",
        "isGoBackM": "",
        "backHome": "",
        "TgoError": "1",
    }

    if claim and not claim():
        return BookingResult(False, error="已取消")
    try:
        r = _http(verbose, "確認", session.post, CONFIRM_TICKET, data=confirm_payload, timeout=30, allow_redirects=False,
                         headers={"Content-Type": "application/x-www-form-urlencoded"})
        if r.status_code in (301, 302, 303):
            location = urljoin(CONFIRM_TICKET, r.headers["Location"])
            if urlsplit(location)[:2] != urlsplit(BASE_URL)[:2]:
                raise ValueError
            r = _http(verbose, "訂位結果", session.get, location, timeout=30, allow_redirects=False)
        r.raise_for_status()
        if not 200 <= r.status_code < 300:
            raise ValueError
        err, data = _page(r.text, 4)
        if err and "pnr-code" not in r.text:
            return BookingResult(False, error=err)
        if (not err and data[0] and not any(c.isspace() for c in data[0])
                and not any(v in data[0] for v in (personal_id, phone, email, jsession)
                            if isinstance(v, str) and len(v) >= 5)):
            pnr, price = data
            detail = f"取票代號: {pnr} | 班次: {selected['id']} | {selected['depart']}→{selected['arrive']} | 金額: {price}"
            return BookingResult(True, pnr=pnr, detail=detail)
    except Exception as exc:
        _debug(verbose, "確認結果不明", exc)
    return BookingResult(False, error="訂票結果不明，請先查詢訂位紀錄，勿重複訂票", unknown=True)


def _parse_trains(soup: BeautifulSoup) -> list:
    trains = []
    for label in soup.select("label.result-item"):
        inp = label.select_one("input")
        if not inp:
            continue
        trains.append({
            "id": inp.get("querycode", ""),
            "depart": inp.get("querydeparture", ""),
            "arrive": inp.get("queryarrival", ""),
            "travel_time": inp.get("queryestimatedtime", ""),
            "form_value": inp.get("value", ""),
        })
    return trains


# ---------------------------------------------------------------------------
# Modes
# ---------------------------------------------------------------------------

def _validate(args):
    if not args.id:
        raise ValueError("需要身分證字號")
    if args.from_station not in STATIONS or args.to_station not in STATIONS:
        raise ValueError("站名錯誤")
    if args.from_station == args.to_station:
        raise ValueError("出發站與到達站不可相同")
    args.date = args.date.replace("-", "/")
    if not re.fullmatch(r"\d{4}/\d{2}/\d{2}", args.date):
        raise ValueError("日期格式錯誤")
    try:
        datetime.strptime(args.date, "%Y/%m/%d")
    except ValueError:
        raise ValueError("日期無效") from None
    _ticket_counts(args.adult, args.child, args.disabled, args.senior, args.student)
    _train_ids(args.train_no)
    if not 0 <= args.min_captcha_confidence <= 1:
        raise ValueError("驗證碼信心門檻須介於 0 和 1")
    if args.command == "monitor" and not 0 < args.peak_interval_min <= args.peak_interval_max:
        raise ValueError("尖峰監控間隔錯誤")
    if args.command == "monitor":
        _parse_peak_window(args.peak_window)
    times = args.time_range.split("-") if getattr(args, "time_range", None) else [args.time]
    if len(times) != (2 if getattr(args, "time_range", None) else 1) or any(
            not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", v.strip()) for v in times):
        raise ValueError("時間格式錯誤")
    if len(times) == 2 and times[0].strip() > times[1].strip():
        raise ValueError("時間範圍錯誤")
    if args.manual_captcha and (not sys.stdin or not sys.stdin.isatty()):
        raise ValueError("手動輸入驗證碼需要互動終端")
    if getattr(args, "interval_min", 1) <= 0 or getattr(args, "interval_max", 1) < getattr(args, "interval_min", 1):
        raise ValueError("監控間隔錯誤")
    if getattr(args, "concurrent", 1) < 1 or getattr(args, "retry", 1) < 1 or getattr(args, "prewarm_seconds", 0) < 0:
        raise ValueError("並發數、重試次數或預熱秒數錯誤")


def _run(args):
    try:
        _validate(args)
        target = _target(args.date, args.target_time) if getattr(args, "target_time", None) or getattr(args, "wait", False) else None
    except ValueError as exc:
        sys.exit("錯誤: " + str(exc))
    if args.line_token:
        _line_warning()
    notify = dict(webhook_url=args.webhook_url, telegram_token=args.telegram_token,
                  telegram_chat_id=args.telegram_chat_id, desktop_notify=not args.no_desktop_notify)
    span = getattr(args, "time_range", None)
    start = span.split("-")[0] if span else args.time
    booking = dict(from_station=STATIONS[args.from_station], to_station=STATIONS[args.to_station],
                   date=args.date, time_val=_time_form_value(start), adult=args.adult,
                   personal_id=args.id, phone=args.phone, email=args.email,
                   seat_prefer={"any": 0, "window": 1, "aisle": 2}[args.seat],
                   child=args.child, disabled=args.disabled, senior=args.senior, student=args.student,
                   train_no=args.train_no, cabin=args.cabin, impersonate=args.impersonate,
                   verbose=args.verbose, min_captcha_confidence=args.min_captcha_confidence)
    _log(f"{args.from_station}→{args.to_station} {args.date} {span or start}")
    if span:
        booking["train_filter_range"] = tuple(map(_time_to_minutes, span.split("-")))
    if args.command == "monitor":
        return _monitor_loop(booking, args.interval_min, args.interval_max, args.manual_captcha, notify,
                             peak_interval_min=args.peak_interval_min, peak_interval_max=args.peak_interval_max,
                             peak_boost=not args.no_peak_boost,
                             peak_window=_parse_peak_window(args.peak_window))
    if target:
        result = rush_book(**booking, concurrent=args.concurrent, max_retry=args.retry,
                           target_time=target, prewarm_seconds=args.prewarm_seconds,
                           sync_clock=not args.no_sync_clock, manual=args.manual_captcha, **notify)
        if not result or not result.success:
            sys.exit(1)
        return
    ocr = _OCRRun()
    for attempt in range(args.retry):
        result = book_once(**booking, auto_captcha=not args.manual_captcha, ocr=ocr)
        if result.success:
            _report(result, verbose=args.verbose, **notify)
            return
        _log(result.error)
        if result.outcome == Outcome.UNKNOWN:
            break
        if attempt + 1 < args.retry:
            time.sleep(random.uniform(1, 3))
    sys.exit(1)


def _slots(span):
    lo, hi = span
    minutes = range(lo, hi + 1, 120) if hi - lo > 120 else (lo,)
    return list(dict.fromkeys(_time_form_value(f"{m//60:02}:{m%60:02}") for m in minutes))


def _parse_peak_window(spec: str) -> tuple[int, int]:
    parts = spec.split("-") if spec else []
    if len(parts) != 2 or any(not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", p.strip()) for p in parts):
        raise ValueError("尖峰時段格式錯誤，應為 HH:MM-HH:MM")
    start, end = _time_to_minutes(parts[0].strip()), _time_to_minutes(parts[1].strip())
    if start == end:
        raise ValueError("尖峰時段起迄不可相同")
    return start, end


def _in_peak_window(now_minutes: int, window: tuple[int, int]) -> bool:
    start, end = window
    return start <= now_minutes < end if start < end else (now_minutes >= start or now_minutes < end)


def _monitor_loop(booking, interval_min=30, interval_max=90, manual=False, notify=None, clock=time,
                  *, peak_interval_min=10, peak_interval_max=20, peak_boost=True, peak_window=(0, 180)):
    # 一輪只持有一個 session，等待期間不跨執行緒交接。
    ocr = _OCRRun()
    booking = booking.copy()
    span = booking.get("train_filter_range")
    slots = cycle(_slots(span)) if span and span[1] - span[0] > 120 else None
    poll = clock.perf_counter()
    failures = 0
    try:
        while True:
            _wait_until(poll - (0 if manual else 8), clock)
            if slots:
                booking["time_val"] = next(slots)
            result = book_once(**booking, auto_captcha=not manual, ocr=ocr,
                               poll_at=poll, clock=clock, ttl=20 if not manual else 120)
            if result.success:
                _report(result, verbose=booking.get("verbose", False), **(notify or {}))
                return result
            _log(result.error)
            if result.outcome == Outcome.UNKNOWN:
                # Compose on-failure 不可重新送出結果不明的訂單。
                return result
            _wait_until(poll, clock)
            if "驗證碼" in result.error or "security code" in result.error.lower():
                failures = min(5, failures + 1)
                delay = min(30, 2 ** failures)
            else:
                failures = 0
                now = datetime.fromtimestamp(clock.time(), TW_TZ)
                now_minutes = now.hour * 60 + now.minute
                if peak_boost and _in_peak_window(now_minutes, peak_window):
                    delay = random.uniform(min(interval_min, peak_interval_min), min(interval_max, peak_interval_max))
                else:
                    delay = random.uniform(interval_min, interval_max)
            poll = clock.perf_counter() + delay
            if delay <= 8:
                _wait_until(poll, clock)
    except KeyboardInterrupt:
        _log("已停止監控")


def cmd_test(verbose=False, impersonate=BROWSER_IMPERSONATE):
    try:
        with _owned_session(impersonate, verbose) as session:
            r = _http(verbose, "首頁", session.get, BOOKING_PAGE, timeout=30)
            r.raise_for_status()
            err, fields = _page(r.text, 1)
            if err or not session.cookies.get("JSESSIONID"):
                sys.exit("連線測試失敗：找不到訂票表單或 session")
            img = _http(verbose, "驗證碼", session.get, BASE_URL + fields[0], timeout=15)
            img.raise_for_status()
            start = time.perf_counter()
            text, confidence = _preprocess_captcha_with_confidence(img.content)
            _debug(verbose, f"OCR 信心 {confidence:.3f} {(time.perf_counter()-start)*1000:.1f} ms")
            if not text:
                sys.exit("驗證碼辨識失敗")
            _log("連線測試完成!")
    except Exception as exc:
        _debug(verbose, "連線測試", exc)
        sys.exit("連線測試失敗")


def _beep():
    """終端提示音"""
    print("\a" * 3)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _diagnostics(p):
    p.add_argument("-v", "--verbose", action="store_true", help="顯示連線及辨識耗時")
    p.add_argument("--impersonate", default=os.getenv("THSR_IMPERSONATE") or BROWSER_IMPERSONATE,
                   help="curl_cffi 瀏覽器設定（預設 chrome）")


def _add_common_args(p, require_personal=False):
    """加入 book/monitor 共用的參數"""
    cfg = _load_config()
    p.add_argument("--from", dest="from_station", help="出發站 (例: 台北)")
    p.add_argument("--to", dest="to_station", help="到達站 (例: 左營)")
    p.add_argument("--date", help="搭車日期 (YYYY/MM/DD 或 YYYY-MM-DD)")
    _diagnostics(p)
    p.add_argument("--time-range", help="時間範圍 HH:MM-HH:MM")
    p.add_argument("--train-no", help="限定車次，以逗號分隔")
    p.add_argument("--cabin", choices=["standard", "business"], default="standard", help="標準或商務車廂")
    for flag, label in (("child", "孩童"), ("disabled", "愛心"), ("senior", "敬老"), ("student", "大學生")):
        p.add_argument("--" + flag, type=int, default=0, help=label + "票數")
    p.add_argument("--min-captcha-confidence", type=float, default=0.5, help="驗證碼最低信心值（0 停用）")
    p.add_argument("--no-desktop-notify", action="store_true", help="停用 macOS 通知")
    p.add_argument("--adult", type=int, default=1, help="成人票數 (預設: 1)")
    p.add_argument("--id", default=os.getenv("THSR_ID") or cfg.get("id", ""), help="身分證字號 (已儲存則自動帶入)")
    p.add_argument("--phone", default=os.getenv("THSR_PHONE") or cfg.get("phone", ""), help="手機號碼")
    p.add_argument("--email", default=os.getenv("THSR_EMAIL") or cfg.get("email", ""), help="Email")
    p.add_argument("--seat", choices=["any", "window", "aisle"], default="any", help="座位偏好")
    p.add_argument("--manual-captcha", action="store_true", help="手動輸入驗證碼")
    p.add_argument("--line-token", default="", help="LINE Notify 已停用")
    p.add_argument("--webhook-url", default=os.getenv("THSR_WEBHOOK_URL", ""), help="通知 Webhook")
    p.add_argument("--telegram-token", default=os.getenv("THSR_TELEGRAM_TOKEN", ""), help="Telegram 機器人權杖")
    p.add_argument("--telegram-chat-id", default=os.getenv("THSR_TELEGRAM_CHAT_ID", ""), help="Telegram 聊天室 ID")


def main():
    parser = argparse.ArgumentParser(
        prog="thsr",
        description="台灣高鐵搶票 CLI 工具",
    )
    sub = parser.add_subparsers(dest="command")

    # -- go（互動模式）--
    sub.add_parser("go", help="互動選單模式（推薦）")

    # -- book --
    p_book = sub.add_parser("book", help="立即訂票 / 定時搶票")
    _add_common_args(p_book)
    p_book.add_argument("--time", default="08:00", help="出發時間 HH:MM")
    p_book.add_argument("--wait", action="store_true", help="等到 00:00 開賣時間才搶")
    p_book.add_argument("--concurrent", type=int, default=3, help="--wait 模式並發 session 數 (預設: 3)")
    p_book.add_argument("--retry", type=int, default=10, help="最大重試次數 (預設: 10)")

    p_book.add_argument("--no-sync-clock", action="store_true", help="停用伺服器校時")
    p_book.add_argument("--prewarm-seconds", type=int, default=8, help="提前預熱秒數（預設 8）")
    p_book.add_argument("--target-time", help="指定開賣時間 YYYY/MM/DD HH:MM:SS（台灣時間）")

    # -- monitor --
    p_mon = sub.add_parser("monitor", help="監控退票模式")
    _add_common_args(p_mon)
    p_mon.add_argument("--time", default="08:00", help="出發時間 HH:MM")
    p_mon.add_argument("--peak-window", default="00:00-03:00", help="尖峰加速時段 HH:MM-HH:MM（預設 00:00-03:00，支援跨午夜）")
    p_mon.add_argument("--peak-interval-min", type=int, default=10, help="尖峰最短間隔秒數")
    p_mon.add_argument("--peak-interval-max", type=int, default=20, help="尖峰最長間隔秒數")
    p_mon.add_argument("--no-peak-boost", action="store_true", help="停用尖峰加速")
    p_mon.add_argument("--interval-min", type=int, default=30, help="最短查詢間隔秒數 (預設: 30)")
    p_mon.add_argument("--interval-max", type=int, default=90, help="最長查詢間隔秒數 (預設: 90)")

    # -- config --
    p_cfg = sub.add_parser("config", help="設定個人資料")
    p_cfg_sub = p_cfg.add_subparsers(dest="config_action", required=True)

    p_set = p_cfg_sub.add_parser("set", help="儲存個資")
    p_set.add_argument("--id", help="身分證字號")
    p_set.add_argument("--phone", help="手機號碼")
    p_set.add_argument("--email", help="Email")

    p_cfg_sub.add_parser("show", help="顯示已儲存的個資")
    p_cfg_sub.add_parser("clear", help="清除個資")

    # -- stations --
    sub.add_parser("stations", help="列出所有車站")

    # -- test --
    _diagnostics(sub.add_parser("test", help="測試與高鐵系統的連線"))
    history = sub.add_parser("history", help="檢視訂票紀錄")
    history.add_argument("--clear", action="store_true", help="清空本機訂票紀錄")

    args = parser.parse_args()

    # 沒給指令或 go → 互動模式
    if args.command is None or args.command == "go":
        mode = _interactive_select("選擇模式：", ["訂票 (book)", "監控搶票 (monitor)"])
        command = "monitor" if "monitor" in mode else "book"
        _interactive_book_or_monitor(command, parser.parse_args([command]))
        return

    if args.command == "config":
        cmd_config(args)
        return

    if args.command == "stations":
        print("代碼  站名")
        print("----  ----")
        for name, code in STATIONS.items():
            print(f"  {code:2d}   {name}")
        return

    if args.command == "test":
        cmd_test(args.verbose, args.impersonate)
        return

    if args.command == "history":
        try:
            rows = _history(clear=args.clear)
            if not rows:
                print("已清空訂票紀錄" if args.clear else "尚無訂票紀錄")
            for row in reversed(rows):
                print(row["timestamp"], row["route"], row["date"], row["detail"])
        except (OSError, ValueError, KeyError):
            sys.exit("無法讀取或更新訂票紀錄")
        return

    if not args.from_station or not args.to_station or not args.date:
        if not sys.stdin or not sys.stdin.isatty():
            parser.error("請指定 --from、--to 和 --date")
        return _interactive_book_or_monitor(args.command, args)
    _run(args)


if __name__ == "__main__":
    try:
        main()
    except EOFError:
        sys.exit("輸入已結束")
