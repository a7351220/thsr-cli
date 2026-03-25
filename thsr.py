#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10,<3.13"
# dependencies = [
#     "curl_cffi>=0.7.0",
#     "beautifulsoup4>=4.12.0",
#     "tensorflow>=2.17.0,<2.20",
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
import json
import os
import random
import sys
import time
import uuid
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

CONFIG_PATH = os.path.expanduser("~/.thsr-cli.json")


def _load_config() -> dict:
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "r") as f:
            return json.load(f)
    return {}


def _save_config(cfg: dict):
    with open(CONFIG_PATH, "w") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.chmod(CONFIG_PATH, 0o600)  # 只有自己能讀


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
    masked_id = pid[:3] + "****" + pid[-2:] if len(pid) > 5 else pid
    print(f"  身分證: {masked_id}")
    print(f"  手機:   {cfg.get('phone', '(未設定)')}")
    print(f"  Email:  {cfg.get('email', '(未設定)')}")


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


def _interactive_book_or_monitor(mode: str):
    """互動模式：依序選擇出發站、到達站、日期、時間"""
    cfg = _load_config()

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
    if mode == "monitor":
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
    adult = int(adult_str) if adult_str.isdigit() else 1

    # 座位
    seat_sel = _interactive_select("座位偏好：", ["不指定", "靠窗", "走道"])
    seat = {"不指定": "any", "靠窗": "window", "走道": "aisle"}[seat_sel]

    # 個資（從 config 帶入）
    pid = cfg.get("id", "")
    phone = cfg.get("phone", "")
    email = cfg.get("email", "")
    if pid:
        masked = pid[:3] + "****" + pid[-2:]
        use = input(f"\n使用已儲存的個資？({masked} / {phone}) [Y/n]: ").strip()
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
    print(f"  票數: 成人 x{adult}")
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

    # 組裝參數執行
    from_id = STATIONS[from_station]
    to_id = STATIONS[to_station]
    time_form = _time_form_value(time_val)
    seat_code = {"any": 0, "window": 1, "aisle": 2}[seat]

    if mode == "monitor":
        filter_range = None
        if time_range:
            parts = time_range.split("-")
            filter_range = (_time_to_minutes(parts[0]), _time_to_minutes(parts[1]))
        _monitor_loop(
            from_id, to_id, from_station, to_station, date_val, time_form,
            time_range, adult, pid, phone, email, seat_code, filter_range,
        )
    elif wait_midnight:
        _wait_until_midnight(date_val)
        rush_book(
            from_station=from_id, to_station=to_id, date=date_val,
            time_val=time_form, adult=adult, personal_id=pid,
            phone=phone, email=email, seat_prefer=seat_code,
            concurrent=concurrent, max_retry=10,
        )
    else:
        _log(f"訂票: {from_station}→{to_station} {date_val} {time_val}")
        for attempt in range(1, 6):
            _log(f"第 {attempt}/5 次嘗試...")
            result = book_once(
                from_station=from_id, to_station=to_id, date=date_val,
                time_val=time_form, adult=adult, personal_id=pid,
                phone=phone, email=email, seat_prefer=seat_code,
            )
            if result.success:
                _log(f"訂票成功! {result.detail}")
                _beep()
                return
            _log(f"失敗: {result.error}")
            if attempt < 5:
                time.sleep(random.uniform(1, 3))
        _log("所有嘗試都失敗了")


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------

BROWSER_IMPERSONATE = "chrome120"


def _new_session() -> requests.Session:
    """建立模擬 Chrome TLS 指紋的 session"""
    s = requests.Session(impersonate=BROWSER_IMPERSONATE)
    s.headers.update({
        "Accept-Language": "zh-TW,zh;q=0.9,en-US;q=0.8,en;q=0.7",
        "Referer": BOOKING_PAGE,
    })
    return s


def _parse_errors(soup: BeautifulSoup) -> Optional[str]:
    errs = [e.get_text(strip=True) for e in soup.select("span.feedbackPanelERROR")]
    return "\n".join(errs) if errs else None


# ---------------------------------------------------------------------------
# CAPTCHA
# ---------------------------------------------------------------------------

_thsr_model = None
_ocr_fail_count = 0

# 高鐵驗證碼字元集（只有 23 個）
_CAPTCHA_CHARS = list("23456789CDFGHKMNPRTVWYZ")

MODEL_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ocr", "thsr_prediction_model_250827.keras")


def _get_thsr_model():
    """載入 THSR 專用 CNN+RNN OCR 模型"""
    global _thsr_model
    if _thsr_model is not None:
        return _thsr_model
    try:
        os.environ["TF_CPP_MIN_LOG_LEVEL"] = "3"
        import logging
        logging.getLogger("tensorflow").setLevel(logging.ERROR)

        import tensorflow as tf
        import keras
        from keras import ops, layers

        # CTC Layer（模型載入需要）
        def ctc_batch_cost(y_true, y_pred, input_length, label_length):
            label_length = ops.cast(ops.squeeze(label_length, axis=-1), dtype="int32")
            input_length = ops.cast(ops.squeeze(input_length, axis=-1), dtype="int32")
            sparse_labels = ops.cast(_ctc_label_dense_to_sparse(y_true, label_length), dtype="int32")
            y_pred = ops.log(ops.transpose(y_pred, axes=[1, 0, 2]) + keras.backend.epsilon())
            return ops.expand_dims(
                tf.compat.v1.nn.ctc_loss(inputs=y_pred, labels=sparse_labels, sequence_length=input_length), 1
            )

        def _ctc_label_dense_to_sparse(labels, label_lengths):
            label_shape = ops.shape(labels)
            num_batches_tns = ops.stack([label_shape[0]])
            max_num_labels_tns = ops.stack([label_shape[1]])
            def range_less_than(old_input, current_input):
                return ops.expand_dims(ops.arange(ops.shape(old_input)[1]), 0) < tf.fill(max_num_labels_tns, current_input)
            init = ops.cast(tf.fill([1, label_shape[1]], 0), dtype="bool")
            dense_mask = tf.compat.v1.scan(range_less_than, label_lengths, initializer=init, parallel_iterations=1)
            dense_mask = dense_mask[:, 0, :]
            label_array = ops.reshape(ops.tile(ops.arange(0, label_shape[1]), num_batches_tns), label_shape)
            label_ind = tf.compat.v1.boolean_mask(label_array, dense_mask)
            batch_array = ops.transpose(ops.reshape(ops.tile(ops.arange(0, label_shape[0]), max_num_labels_tns), tf.reverse(label_shape, [0])))
            batch_ind = tf.compat.v1.boolean_mask(batch_array, dense_mask)
            indices = ops.transpose(ops.reshape(ops.concatenate([batch_ind, label_ind], axis=0), [2, -1]))
            vals_sparse = tf.compat.v1.gather_nd(labels, indices)
            return tf.SparseTensor(ops.cast(indices, dtype="int64"), vals_sparse, ops.cast(label_shape, dtype="int64"))

        @keras.saving.register_keras_serializable()
        class CTCLayer(keras.layers.Layer):
            def __init__(self, name=None, **kwargs):
                super().__init__(name=name, **kwargs)
                self.loss_fn = ctc_batch_cost
            def call(self, y_true, y_pred):
                batch_len = ops.cast(ops.shape(y_true)[0], dtype="int64")
                input_length = ops.cast(ops.shape(y_pred)[1], dtype="int64")
                label_length = ops.cast(ops.shape(y_true)[1], dtype="int64")
                input_length = input_length * ops.ones(shape=(batch_len, 1), dtype="int64")
                label_length = label_length * ops.ones(shape=(batch_len, 1), dtype="int64")
                loss = self.loss_fn(y_true, y_pred, input_length, label_length)
                self.add_loss(loss)
                return y_pred
            def get_config(self):
                return super().get_config()

        model = keras.models.load_model(MODEL_PATH, custom_objects={
            "CTCLayer": CTCLayer, "ctc_batch_cost": ctc_batch_cost,
            "ctc_label_dense_to_sparse": _ctc_label_dense_to_sparse,
        })
        # 取 prediction model（去掉 CTC layer）
        try:
            pred_model = keras.models.Model(model.input[0], model.get_layer(name="dense2").output)
        except Exception:
            pred_model = model

        # 字元對照
        char_to_num = layers.StringLookup(vocabulary=_CAPTCHA_CHARS, mask_token=None)
        num_to_char = layers.StringLookup(vocabulary=char_to_num.get_vocabulary(), mask_token=None, invert=True)

        _thsr_model = (pred_model, num_to_char, tf)
        return _thsr_model
    except Exception as e:
        _log(f"模型載入失敗: {e}")
        return None


def _preprocess_captcha_for_model(img_bytes: bytes) -> Optional[str]:
    """用 THSR-Sniper 的前處理 + CNN 模型辨識驗證碼"""
    import io
    import tempfile
    from PIL import Image, ImageFilter, ImageEnhance

    result = _get_thsr_model()
    if result is None:
        return None
    pred_model, num_to_char, tf = result

    # 圖片前處理（對應 THSR-Sniper 的 image_processor balanced mode）
    img = Image.open(io.BytesIO(img_bytes)).convert("RGB")

    # Resize to 160x50 with padding
    w, h = img.size
    scale = min(160 / w, 50 / h)
    new_w, new_h = int(w * scale), int(h * scale)
    resized = img.resize((new_w, new_h), Image.Resampling.LANCZOS)
    canvas = Image.new("RGB", (160, 50), (255, 255, 255))
    canvas.paste(resized, ((160 - new_w) // 2, (50 - new_h) // 2))

    # Denoise + contrast + sharpen (balanced mode)
    denoised = canvas.filter(ImageFilter.MedianFilter(size=3))
    contrast = ImageEnhance.Contrast(denoised).enhance(1.5)
    bright = ImageEnhance.Brightness(contrast).enhance(1.1)
    sharp = bright.filter(ImageFilter.UnsharpMask(radius=1, percent=120, threshold=5))

    # 存成暫存 JPEG 給 TF 讀取
    with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as f:
        sharp.save(f, format="JPEG", quality=95)
        tmp_path = f.name

    try:
        # TF 前處理
        img_tensor = tf.io.read_file(tmp_path)
        img_tensor = tf.io.decode_jpeg(img_tensor, channels=1)
        img_tensor = tf.image.convert_image_dtype(img_tensor, tf.float32)
        img_tensor = tf.image.resize(img_tensor, [50, 160])
        img_tensor = tf.transpose(img_tensor, perm=[1, 0, 2])
        img_tensor = tf.expand_dims(img_tensor, axis=0)

        # 預測
        pred = pred_model.predict(img_tensor, verbose=0)

        # CTC decode
        from keras import ops
        import numpy as np
        input_len = np.ones(pred.shape[0]) * pred.shape[1]
        y_pred = ops.log(ops.transpose(pred, axes=[1, 0, 2]) + 1e-7)
        input_length = tf.cast(input_len, dtype="int32")
        decoded, _ = tf.nn.ctc_greedy_decoder(inputs=y_pred, sequence_length=input_length)
        dense = tf.sparse.to_dense(decoded[0], default_value=-1)
        text = tf.strings.reduce_join(num_to_char(dense[0, :4])).numpy().decode("utf-8")
        text = text.replace("[UNK]", "")

        if len(text) >= 4:
            return text
    except Exception as e:
        _log(f"模型辨識錯誤: {e}")
    finally:
        os.unlink(tmp_path)
    return None


def _solve_captcha(img_bytes: bytes, manual: bool = False) -> Optional[str]:
    """辨識驗證碼：優先用 THSR 專用模型，失敗切手動"""
    global _ocr_fail_count

    if not manual and _ocr_fail_count < 5:
        result = _preprocess_captcha_for_model(img_bytes)
        if result:
            _ocr_fail_count = 0
            return result
        _ocr_fail_count += 1
        _log(f"OCR 辨識失敗 (連續 {_ocr_fail_count} 次)")
        if _ocr_fail_count >= 5:
            _log("OCR 連續失敗太多次，切換為手動輸入")

    if manual or _ocr_fail_count >= 5:
        return _manual_captcha(img_bytes)

    return None


def _manual_captcha(img_bytes: bytes) -> Optional[str]:
    """手動輸入驗證碼"""
    import tempfile
    path = os.path.join(tempfile.gettempdir(), "thsr_captcha.jpg")
    with open(path, "wb") as f:
        f.write(img_bytes)
    try:
        import subprocess
        subprocess.Popen(["open", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass
    print(f"  驗證碼圖片: {path}")
    print(f"  請輸入驗證碼：", end=" ")
    return input().strip()


# ---------------------------------------------------------------------------
# Line Notify
# ---------------------------------------------------------------------------

def _notify_line(token: str, msg: str):
    try:
        requests.post(
            "https://notify-api.line.me/api/notify",
            headers={"Authorization": f"Bearer {token}"},
            data={"message": msg},
            timeout=10,
        )
    except Exception as e:
        _log(f"Line 通知失敗: {e}")


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

def _log(msg: str):
    now = datetime.now(TW_TZ).strftime("%m/%d %H:%M:%S")
    print(f"[{now}] {msg}")


# ---------------------------------------------------------------------------
# Core booking flow
# ---------------------------------------------------------------------------

class BookingResult:
    def __init__(self, success: bool, pnr: str = "", detail: str = "", error: str = ""):
        self.success = success
        self.pnr = pnr
        self.detail = detail
        self.error = error


class PrewarmedSession:
    """預熱好的 session：已建立連線、解好驗證碼、準備好 payload"""
    def __init__(self):
        self.session = None
        self.jsession = None
        self.captcha = None
        self.search_by = "1"
        self.trip_type = "0"
        self.ready = False
        self.error = None


def _prewarm_session(idx: int) -> PrewarmedSession:
    """建立一個預熱好的 session"""
    pw = PrewarmedSession()
    try:
        pw.session = _new_session()
        r = pw.session.get(BOOKING_PAGE, timeout=30)
        r.raise_for_status()

        pw.jsession = pw.session.cookies.get("JSESSIONID")
        if not pw.jsession:
            pw.error = "無法取得 session"
            return pw

        soup = BeautifulSoup(r.text, "html.parser")

        # 驗證碼
        img_el = soup.select_one("#BookingS1Form_homeCaptcha_passCode")
        if not img_el:
            pw.error = "找不到驗證碼"
            return pw
        img_r = pw.session.get(f"{BASE_URL}{img_el.get('src')}", timeout=15)
        pw.captcha = _solve_captcha(img_r.content)
        if not pw.captcha:
            pw.error = "驗證碼辨識失敗"
            return pw

        # 隱藏參數
        for tag in soup.select("input[name='bookingMethod']"):
            if tag.has_attr("checked"):
                pw.search_by = tag.get("value")
                break
        trip_el = soup.select_one("#BookingS1Form_tripCon_typesoftrip")
        if trip_el:
            sel = trip_el.select_one("[selected='selected']")
            if sel:
                pw.trip_type = sel.get("value", "0")

        pw.ready = True
        _log(f"  Session #{idx+1} 就緒 (驗證碼: {pw.captcha})")

    except Exception as e:
        pw.error = str(e)
    return pw


def _submit_prewarm(
    pw: PrewarmedSession, from_station: int, to_station: int,
    date: str, time_val: str, adult: int, personal_id: str,
    phone: str, email: str, seat_prefer: int = 0,
    train_filter_range: tuple = None,
) -> BookingResult:
    """用預熱好的 session 直接送出訂票（跳過連線和驗證碼步驟）"""
    if not pw.ready:
        return BookingResult(False, error=f"Session 未就緒: {pw.error}")

    # Step 1: 送出表單（已有 session + captcha）
    payload = {
        "selectStartStation": str(from_station),
        "selectDestinationStation": str(to_station),
        "bookingMethod": pw.search_by,
        "tripCon:typesoftrip": pw.trip_type,
        "toTimeInputField": date,
        "toTimeTable": time_val,
        "homeCaptcha:securityCode": pw.captcha,
        "seatCon:seatRadioGroup": str(seat_prefer),
        "BookingS1Form:hf:0": "",
        "trainCon:trainRadioGroup": "0",
        "ticketPanel:rows:0:ticketAmount": f"{adult}F",
        "ticketPanel:rows:1:ticketAmount": "0H",
        "ticketPanel:rows:2:ticketAmount": "0W",
        "ticketPanel:rows:3:ticketAmount": "0E",
        "ticketPanel:rows:4:ticketAmount": "0P",
    }

    try:
        r = pw.session.post(
            SUBMIT_FORM.format(pw.jsession),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            data=payload, timeout=30,
        )
        r.raise_for_status()
    except Exception as e:
        return BookingResult(False, error=f"表單送出失敗: {e}")

    soup = BeautifulSoup(r.text, "html.parser")
    err = _parse_errors(soup)
    if err:
        return BookingResult(False, error=err)

    # Step 2: 選班次
    trains = _parse_trains(soup)
    if not trains:
        return BookingResult(False, error="查無可用班次")

    selected = None
    if train_filter_range:
        min_m, max_m = train_filter_range
        for t in trains:
            dep_m = _time_to_minutes(t["depart"])
            if min_m <= dep_m <= max_m:
                selected = t
                break
        if not selected:
            available = ", ".join(f"{t['id']}({t['depart']})" for t in trains[:5])
            return BookingResult(False, error=f"時間範圍內無班次 (可用: {available})")
    else:
        selected = trains[0]

    _log(f"選擇班次: {selected['id']} {selected['depart']}→{selected['arrive']}")

    try:
        r = pw.session.post(
            CONFIRM_TRAIN,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            data={"TrainQueryDataViewPanel:TrainGroup": selected["form_value"], "BookingS2Form:hf:0": ""},
            timeout=30,
        )
        r.raise_for_status()
    except Exception as e:
        return BookingResult(False, error=f"選擇班次失敗: {e}")

    soup = BeautifulSoup(r.text, "html.parser")
    err = _parse_errors(soup)
    if err:
        return BookingResult(False, error=err)

    # Step 3: 填個資確認
    member_radio = "0"
    el = soup.select_one("#memberSystemRadio3")
    if el:
        member_radio = el.get("value", "0")

    try:
        r = pw.session.post(
            CONFIRM_TICKET,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            data={
                "dummyId": personal_id, "dummyPhone": phone, "email": email,
                "agree": "on", "idInputRadio": "0", "diffOver": "1",
                "TicketMemberSystemInputPanel:TakerMemberSystemDataView:memberSystemRadioGroup": member_radio,
                "BookingS3FormSP:hf:0": "", "isGoBackM": "", "backHome": "", "TgoError": "1",
            },
            timeout=30,
        )
        r.raise_for_status()
    except Exception as e:
        return BookingResult(False, error=f"確認訂票失敗: {e}")

    soup = BeautifulSoup(r.text, "html.parser")
    err = _parse_errors(soup)
    if err:
        return BookingResult(False, error=err)

    pnr_el = soup.select_one("p.pnr-code span")
    if not pnr_el:
        return BookingResult(False, error="找不到取票代號")

    pnr = pnr_el.get_text(strip=True)
    price_el = soup.select_one("#setTrainTotalPriceValue")
    price = price_el.get_text(strip=True) if price_el else "?"
    detail = f"取票代號: {pnr} | 班次: {selected['id']} | {selected['depart']}→{selected['arrive']} | 金額: {price}"
    return BookingResult(True, pnr=pnr, detail=detail)


def rush_book(
    from_station: int, to_station: int, date: str, time_val: str,
    adult: int, personal_id: str, phone: str, email: str,
    seat_prefer: int = 0, concurrent: int = 3, max_retry: int = 10,
    line_token: str = "",
):
    """搶票模式：預熱多個 session，00:00 到了並發送出"""
    import threading

    _log(f"搶票模式：{concurrent} 個並發 session，最多重試 {max_retry} 輪")

    success_result = None
    lock = threading.Lock()

    def _worker(pw, worker_id):
        nonlocal success_result
        with lock:
            if success_result:
                return
        result = _submit_prewarm(
            pw, from_station, to_station, date, time_val,
            adult, personal_id, phone, email, seat_prefer,
        )
        with lock:
            if result.success and not success_result:
                success_result = result

    for round_num in range(1, max_retry + 1):
        if success_result:
            break

        _log(f"第 {round_num}/{max_retry} 輪：預熱 {concurrent} 個 session...")

        # 並發預熱
        sessions = []
        warmup_threads = []
        for i in range(concurrent):
            sessions.append(None)
            def _warmup(idx=i):
                sessions[idx] = _prewarm_session(idx)
            t = threading.Thread(target=_warmup)
            warmup_threads.append(t)
            t.start()
        for t in warmup_threads:
            t.join()

        ready = [s for s in sessions if s and s.ready]
        _log(f"就緒: {len(ready)}/{concurrent}")

        if not ready:
            _log("全部預熱失敗，重試...")
            time.sleep(1)
            continue

        # 並發送出
        _log("送出訂票!")
        threads = []
        for i, pw in enumerate(ready):
            t = threading.Thread(target=_worker, args=(pw, i))
            threads.append(t)
            t.start()
        for t in threads:
            t.join()

        if success_result:
            _log(f"搶票成功! {success_result.detail}")
            if line_token:
                _notify_line(line_token, f"\n高鐵搶票成功!\n{success_result.detail}")
            _beep()
            return success_result

        _log("本輪全部失敗，1 秒後下一輪...")
        time.sleep(1)

    _log("所有輪次都失敗了")
    return None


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
) -> BookingResult:
    """執行一次完整訂票流程，回傳結果"""

    session = _new_session()

    # --- Step 1: 取得訂票頁面 + JSESSIONID ---
    try:
        r = session.get(BOOKING_PAGE, timeout=30)
        r.raise_for_status()
    except Exception as e:
        return BookingResult(False, error=f"連線失敗: {e}")

    jsession = session.cookies.get("JSESSIONID")
    if not jsession:
        return BookingResult(False, error="無法取得 session")

    soup = BeautifulSoup(r.text, "html.parser")

    # --- Step 2: 下載驗證碼 + 辨識 ---
    img_el = soup.select_one("#BookingS1Form_homeCaptcha_passCode")
    if not img_el:
        return BookingResult(False, error="找不到驗證碼元素")
    img_url = f"{BASE_URL}{img_el.get('src')}"

    try:
        img_r = session.get(img_url, timeout=15)
        img_r.raise_for_status()
    except Exception as e:
        return BookingResult(False, error=f"驗證碼下載失敗: {e}")

    captcha = _solve_captcha(img_r.content, manual=not auto_captcha)
    if not captcha:
        return BookingResult(False, error="驗證碼辨識失敗")
    _log(f"驗證碼: {captcha}")

    # 解析頁面隱藏參數
    search_by = "1"
    for tag in soup.select("input[name='bookingMethod']"):
        if tag.has_attr("checked"):
            search_by = tag.get("value")
            break

    trip_el = soup.select_one("#BookingS1Form_tripCon_typesoftrip")
    trip_type = "0"
    if trip_el:
        sel = trip_el.select_one("[selected='selected']")
        if sel:
            trip_type = sel.get("value", "0")

    # --- Step 3: 送出訂票表單 ---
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
        "trainCon:trainRadioGroup": "0",  # 標準車廂
        "ticketPanel:rows:0:ticketAmount": f"{adult}F",
        "ticketPanel:rows:1:ticketAmount": "0H",
        "ticketPanel:rows:2:ticketAmount": "0W",
        "ticketPanel:rows:3:ticketAmount": "0E",
        "ticketPanel:rows:4:ticketAmount": "0P",
    }

    try:
        r = session.post(
            SUBMIT_FORM.format(jsession),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            data=payload,
            timeout=30,
        )
        r.raise_for_status()
    except Exception as e:
        return BookingResult(False, error=f"表單送出失敗: {e}")

    soup = BeautifulSoup(r.text, "html.parser")
    err = _parse_errors(soup)
    if err:
        return BookingResult(False, error=err)

    # --- Step 4: 選擇班次 ---
    trains = _parse_trains(soup)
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
            available = ", ".join(f"{t['id']}({t['depart']})" for t in trains[:5])
            return BookingResult(False, error=f"時間範圍內無班次 (可用: {available})")
    else:
        selected = trains[0]

    _log(f"選擇班次: {selected['id']} {selected['depart']}→{selected['arrive']}")

    train_payload = {
        "TrainQueryDataViewPanel:TrainGroup": selected["form_value"],
        "BookingS2Form:hf:0": "",
    }
    try:
        r = session.post(
            CONFIRM_TRAIN,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            data=train_payload,
            timeout=30,
        )
        r.raise_for_status()
    except Exception as e:
        return BookingResult(False, error=f"選擇班次失敗: {e}")

    soup = BeautifulSoup(r.text, "html.parser")
    err = _parse_errors(soup)
    if err:
        return BookingResult(False, error=err)

    # --- Step 5: 填個資 + 確認 ---
    # 解析會員 radio
    member_radio = "0"
    el = soup.select_one("#memberSystemRadio3")
    if el:
        member_radio = el.get("value", "0")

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

    try:
        r = session.post(
            CONFIRM_TICKET,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            data=confirm_payload,
            timeout=30,
        )
        r.raise_for_status()
    except Exception as e:
        return BookingResult(False, error=f"確認訂票失敗: {e}")

    soup = BeautifulSoup(r.text, "html.parser")
    err = _parse_errors(soup)
    if err:
        return BookingResult(False, error=err)

    # --- 解析結果 ---
    pnr_el = soup.select_one("p.pnr-code span")
    if not pnr_el:
        return BookingResult(False, error="訂票似乎失敗，找不到取票代號")

    pnr = pnr_el.get_text(strip=True)
    price_el = soup.select_one("#setTrainTotalPriceValue")
    price = price_el.get_text(strip=True) if price_el else "?"

    detail = f"取票代號: {pnr} | 班次: {selected['id']} | {selected['depart']}→{selected['arrive']} | 金額: {price}"
    return BookingResult(True, pnr=pnr, detail=detail)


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

def cmd_book(args):
    """立即訂票 / 定時搶票"""
    from_id = STATIONS.get(args.from_station)
    to_id = STATIONS.get(args.to_station)
    if not from_id or not to_id:
        print(f"站名錯誤。可用站名: {', '.join(STATIONS.keys())}")
        sys.exit(1)

    date = args.date.replace("-", "/")
    time_val = _time_form_value(args.time)
    seat_code = {"any": 0, "window": 1, "aisle": 2}.get(args.seat, 0)

    _log(f"訂票: {args.from_station}→{args.to_station} {date} {args.time}")

    # --wait 模式：等到 00:00 + 並發搶票
    if args.wait:
        concurrent = getattr(args, "concurrent", 3)
        _wait_until_midnight(date)
        result = rush_book(
            from_station=from_id, to_station=to_id, date=date,
            time_val=time_val, adult=args.adult, personal_id=args.id,
            phone=args.phone, email=args.email, seat_prefer=seat_code,
            concurrent=concurrent, max_retry=args.retry,
            line_token=args.line_token,
        )
        if not result:
            sys.exit(1)
        return

    # 一般模式
    max_retry = args.retry
    for attempt in range(1, max_retry + 1):
        _log(f"第 {attempt}/{max_retry} 次嘗試...")
        result = book_once(
            from_station=from_id, to_station=to_id, date=date,
            time_val=time_val, adult=args.adult, personal_id=args.id,
            phone=args.phone, email=args.email,
            auto_captcha=not args.manual_captcha, seat_prefer=seat_code,
        )

        if result.success:
            _log(f"訂票成功! {result.detail}")
            if args.line_token:
                _notify_line(args.line_token, f"\n高鐵訂票成功!\n{result.detail}")
            _beep()
            return
        else:
            _log(f"失敗: {result.error}")
            if "驗證碼" in result.error or "security code" in result.error.lower():
                _log("驗證碼錯誤，立即重試...")
                continue
            if attempt < max_retry:
                wait = random.uniform(1, 3)
                _log(f"等待 {wait:.1f} 秒後重試...")
                time.sleep(wait)

    _log("所有嘗試都失敗了")
    sys.exit(1)


def _monitor_loop(
    from_id, to_id, from_name, to_name, date, time_form,
    time_range_display, adult, pid, phone, email, seat_code,
    filter_range, interval_min=30, interval_max=90, line_token="",
):
    """監控退票核心迴圈（背景預熱 pipeline）"""
    import threading

    _log(f"監控模式啟動: {from_name}→{to_name} {date} {time_range_display}")
    _log(f"間隔: {interval_min}-{interval_max} 秒 | 背景預熱已啟用")
    _log("按 Ctrl+C 停止\n")

    # 背景預熱：在等待期間就把下一個 session 準備好
    next_session = [None]  # 用 list 方便 thread 寫入

    def _bg_prewarm():
        next_session[0] = _prewarm_session(0)

    def _start_prewarm():
        t = threading.Thread(target=_bg_prewarm, daemon=True)
        t.start()
        return t

    # 第一次先預熱
    warmup_thread = _start_prewarm()
    attempt = 0

    while True:
        attempt += 1
        try:
            # 等背景預熱完成
            warmup_thread.join(timeout=60)
            pw = next_session[0]
            next_session[0] = None

            if pw and pw.ready:
                # 用預熱好的 session 送出
                result = _submit_prewarm(
                    pw, from_id, to_id, date, time_form,
                    adult, pid, phone, email, seat_code, filter_range,
                )
            else:
                # 預熱失敗，fallback 到一般模式
                err_msg = pw.error if pw else "預熱超時"
                _log(f"#{attempt} 預熱失敗: {err_msg}，用一般模式...")
                result = book_once(
                    from_station=from_id, to_station=to_id, date=date,
                    time_val=time_form, adult=adult, personal_id=pid,
                    phone=phone, email=email, seat_prefer=seat_code,
                    train_filter_range=filter_range,
                )

            if result.success:
                _log(f"搶票成功! {result.detail}")
                if line_token:
                    _notify_line(line_token, f"\n高鐵搶票成功!\n{result.detail}")
                _beep()
                return

            _log(f"#{attempt} {result.error}")

            # 驗證碼錯誤不等待，直接重試
            if "驗證碼" in result.error or "security code" in result.error.lower():
                warmup_thread = _start_prewarm()
                continue

            # 隨機等待，同時背景預熱下一個
            wait = random.uniform(interval_min, interval_max)
            _log(f"等待 {wait:.0f} 秒（背景預熱中）...")
            warmup_thread = _start_prewarm()  # 等待期間就開始預熱
            time.sleep(wait)

        except KeyboardInterrupt:
            _log("已停止監控")
            return
        except Exception as e:
            _log(f"未預期錯誤: {e}")
            warmup_thread = _start_prewarm()
            time.sleep(10)


def cmd_monitor(args):
    """監控模式：持續掃描退票"""
    from_id = STATIONS.get(args.from_station)
    to_id = STATIONS.get(args.to_station)
    if not from_id or not to_id:
        print(f"站名錯誤。可用站名: {', '.join(STATIONS.keys())}")
        sys.exit(1)

    date = args.date.replace("-", "/")

    if args.time_range:
        parts = args.time_range.split("-")
        range_start = parts[0].strip()
        range_end = parts[1].strip()
        time_val = _time_form_value(range_start)
        filter_range = (_time_to_minutes(range_start), _time_to_minutes(range_end))
    else:
        time_val = _time_form_value(args.time)
        filter_range = None

    _monitor_loop(
        from_id, to_id, args.from_station, args.to_station, date, time_val,
        args.time_range or args.time, args.adult, args.id, args.phone,
        args.email, {"any": 0, "window": 1, "aisle": 2}.get(args.seat, 0),
        filter_range, args.interval_min, args.interval_max, args.line_token,
    )


def _wait_until_midnight(date_str: str):
    """等到開賣日的 00:00:00"""
    # 開賣日 = 搭車日 - 29 天（含當天）
    y, m, d = map(int, date_str.split("/"))
    travel_date = datetime(y, m, d, tzinfo=TW_TZ)
    sale_date = travel_date - timedelta(days=28)
    target = sale_date.replace(hour=0, minute=0, second=0, microsecond=0)

    now = datetime.now(TW_TZ)
    if now >= target:
        _log("已經過了開賣時間，直接開始訂票")
        return

    _log(f"開賣時間: {target.strftime('%Y/%m/%d %H:%M:%S')}")
    while True:
        now = datetime.now(TW_TZ)
        diff = (target - now).total_seconds()
        if diff <= 0:
            break
        if diff > 60:
            _log(f"距離開賣還有 {int(diff//60)} 分 {int(diff%60)} 秒")
            time.sleep(30)
        elif diff > 5:
            _log(f"距離開賣還有 {diff:.1f} 秒")
            time.sleep(1)
        else:
            time.sleep(0.1)  # 最後幾秒高頻等待

    _log("時間到! 開始搶票!")


def cmd_test():
    """測試連線"""
    _log("測試連線到高鐵訂票系統...")
    session = _new_session()

    try:
        r = session.get(BOOKING_PAGE, timeout=30)
        _log(f"HTTP {r.status_code}")
    except Exception as e:
        _log(f"連線失敗: {e}")
        return

    soup = BeautifulSoup(r.text, "html.parser")

    # JSESSIONID
    jsession = session.cookies.get("JSESSIONID")
    _log(f"Session: {'OK' if jsession else 'FAIL'}")

    # 驗證碼
    img_el = soup.select_one("#BookingS1Form_homeCaptcha_passCode")
    if img_el:
        img_url = f"{BASE_URL}{img_el.get('src')}"
        img_r = session.get(img_url, timeout=15)
        _log(f"驗證碼下載: OK ({len(img_r.content)} bytes)")

        # 測試 OCR（THSR 專用模型）
        result = _preprocess_captcha_for_model(img_r.content)
        if result:
            _log(f"驗證碼 OCR: {result}")
        else:
            _log("模型辨識失敗，將使用手動輸入模式")
    else:
        _log("找不到驗證碼元素")

    # 可訂日期
    date_el = soup.select_one("#toTimeInputField")
    if date_el:
        _log(f"可訂日期: {date_el.get('date')} ~ {date_el.get('limit')}")

    _log("連線測試完成!")


def _beep():
    """終端提示音"""
    print("\a" * 3)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _add_common_args(p, require_personal=False):
    """加入 book/monitor 共用的參數"""
    cfg = _load_config()
    p.add_argument("--from", dest="from_station", help="出發站 (例: 台北)")
    p.add_argument("--to", dest="to_station", help="到達站 (例: 左營)")
    p.add_argument("--date", help="搭車日期 (YYYY/MM/DD 或 YYYY-MM-DD)")
    p.add_argument("--adult", type=int, default=1, help="成人票數 (預設: 1)")
    p.add_argument("--id", default=cfg.get("id", ""), help="身分證字號 (已儲存則自動帶入)")
    p.add_argument("--phone", default=cfg.get("phone", ""), help="手機號碼")
    p.add_argument("--email", default=cfg.get("email", ""), help="Email")
    p.add_argument("--seat", choices=["any", "window", "aisle"], default="any", help="座位偏好")
    p.add_argument("--manual-captcha", action="store_true", help="手動輸入驗證碼")
    p.add_argument("--line-token", default="", help="Line Notify token")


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

    # -- monitor --
    p_mon = sub.add_parser("monitor", help="監控退票模式")
    _add_common_args(p_mon)
    p_mon.add_argument("--time", default="08:00", help="出發時間 HH:MM")
    p_mon.add_argument("--time-range", help="時間範圍 HH:MM-HH:MM (例: 07:00-10:00)")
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
    sub.add_parser("test", help="測試與高鐵系統的連線")

    args = parser.parse_args()

    # 沒給指令或 go → 互動模式
    if args.command is None or args.command == "go":
        mode = _interactive_select("選擇模式：", ["訂票 (book)", "監控搶票 (monitor)"])
        _interactive_book_or_monitor("monitor" if "monitor" in mode else "book")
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
        cmd_test()
        return

    if args.command == "book":
        # 缺必要欄位時進互動
        if not args.from_station or not args.to_station or not args.date:
            _interactive_book_or_monitor("book")
            return
        if not args.id:
            print("錯誤: 需要 --id 或先執行 config set")
            sys.exit(1)
        cmd_book(args)
    elif args.command == "monitor":
        if not args.from_station or not args.to_station or not args.date:
            _interactive_book_or_monitor("monitor")
            return
        if not args.id:
            print("錯誤: 需要 --id 或先執行 config set")
            sys.exit(1)
        cmd_monitor(args)


if __name__ == "__main__":
    main()
