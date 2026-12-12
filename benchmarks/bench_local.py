"""Offline synthetic benchmark; no network, no passenger data."""
import io
import sys
from pathlib import Path
from statistics import median
from time import perf_counter_ns

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import thsr


def pages():
    row = '<li class="list-item"><a href="/IMINT/?locale=tw" class="nav-link" title="台灣高鐵"><span class="label">訂票服務及旅客資訊</span></a></li>'
    bodies = [
        '<input name="bookingMethod" value="1" checked>'
        '<select id="BookingS1Form_tripCon_typesoftrip"><option value="0" selected="selected">單程</option></select>'
        '<img id="BookingS1Form_homeCaptcha_passCode" src="/IMINT/captcha"><input id="toTimeInputField">',
        ''.join(f'<label class="result-item"><input type="radio" querycode="06{i:02}" querydeparture="08:{i*5:02}" '
                f'queryarrival="10:{i*5:02}" queryestimatedtime="02:00" value="T{i}">'
                f'<span class="time">08:{i*5:02}</span><span>台北 → 左營</span></label>' for i in range(10)),
        '<input name="dummyId"><input name="dummyPhone"><input id="memberSystemRadio3" value="2"><input name="email">',
        '<p class="pnr-code"><span>TEST1234</span></p><span id="setTrainTotalPriceValue">NT$1,490</span>',
    ]
    for i, body in enumerate(bodies, 1):
        n = (40960 - len(body.encode()) - 200) // len(row.encode())
        yield (f'<html><body><nav><ul>{row*(n//2)}</ul></nav><form id="BookingS{i}Form">'
               f'<input type="hidden" name="hf:0">{body}</form><footer><ul>{row*(n-n//2)}</ul></footer></body></html>')


def measure(fn, n):
    samples = []
    for _ in range(n + 5):
        start = perf_counter_ns()
        fn()
        samples.append((perf_counter_ns() - start) / 1e6)
    return median(samples[5:])


def main():
    totals = [0, 0]
    print("stage bytes BS4_ms fast_ms speedup (median)")
    for stage, page in enumerate(pages(), 1):
        old = lambda: thsr._soup_page(page, stage)
        new = lambda: thsr._page(page, stage)
        assert old() == new() and new()[1]
        if stage == 2:
            assert len(new()[1]) == 10
        a, b = measure(old, 50), measure(new, 500)
        print(stage, len(page.encode()), f"{a:.4f} {b:.4f} {a/b:.1f}x")
        totals[0] += a
        totals[1] += b
    a, b = totals
    print(f"Total {a:.4f} {b:.4f} {a/b:.1f}x")
    f = io.BytesIO()
    Image.fromarray(np.random.default_rng(31).integers(0, 256, (50, 160, 3), dtype=np.uint8)).save(f, "JPEG")
    data = f.getvalue()
    assert thsr._get_onnx_session() is not None
    print("Warm OCR median: %.4f ms" % measure(lambda: thsr._preprocess_captcha_for_model(data), 200))


if __name__ == "__main__":
    main()
