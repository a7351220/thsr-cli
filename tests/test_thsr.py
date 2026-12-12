import io
import os
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

import thsr as t
from benchmarks.bench_local import pages

ROOT = Path(t.__file__).parent
S1, S2, S3, PNR = list(pages())
ERROR = '<span class="feedbackPanelERROR">測試 &amp; 錯誤</span>'
ARGS = (2, 12, "2030/04/01", "800A", 1, "test", "", "")
CLI = "--from 台北 --to 左營 --date 2030-04-01 --id test".split()


class Clock:
    now = 0

    def time(self):
        return self.now

    perf_counter = time

    def sleep(self, secs):
        assert secs > 0
        self.now += secs


class Session:
    def __init__(self, final=PNR):
        self.cookies = {"JSESSIONID": "test"}
        self.final = final
        self.closed = threading.Event()
        self.posts = []
        self.train = S2
        self.confirm = S3

    def close(self):
        self.closed.set()

    def response(self, text):
        if isinstance(text, Exception):
            raise text
        return SimpleNamespace(status_code=200, text=text, content=b"test", raise_for_status=lambda: None)

    def get(self, url, **kw):
        return self.response(S1)

    def post(self, url, **kw):
        self.posts.append((url, kw["data"]))
        return self.response({t.CONFIRM_TRAIN: self.confirm, t.CONFIRM_TICKET: self.final}.get(url, self.train))


class Offline(unittest.TestCase):
    def setUp(self):
        self.out = io.StringIO()
        self.enter(redirect_stdout(self.out))
        self.enter(patch.dict(os.environ, {}, clear=True))
        self.enter(patch.object(t, "CONFIG_PATH", str(Path(self.enter(tempfile.TemporaryDirectory())) / "cfg")))
        self.enter(patch.object(t, "HISTORY_PATH", t.CONFIG_PATH + ".history"))
        self.desktop = self.enter(patch("subprocess.run"))
        self.enter(patch.object(t.requests, "Session", side_effect=AssertionError("offline")))
        self.post = self.enter(patch.object(t.requests, "post"))
        self.session = Session()
        self.new = self.enter(patch.object(t, "_new_session", return_value=self.session))
        self.solve = self.enter(patch.object(t, "_preprocess_captcha_with_confidence", return_value=("2345", 0.9)))
        self.enter(patch.object(t, "_get_onnx_session"))

    def enter(self, cm):
        obj = cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        return obj

    def cli(self, *args):
        with patch.object(sys, "argv", ["thsr.py", *args]):
            t.main()


class Parser(unittest.TestCase):
    def parity(self, page, i):
        self.assertEqual(t._page(page, i), t._soup_page(page, i))

    def test_form(self):
        self.parity(S1.replace('/IMINT/captcha', '/x?a=1&amp;b=2'), 1)

    def test_trains(self):
        self.parity(S2, 2)
        self.assertEqual(len(t._page(S2, 2)[1]), 10)

    def test_reordered(self):
        self.parity(S2.replace('type="radio"', "valueX = 'q'").replace('"', "'").replace('querycode=', 'querycode = '), 2)

    def test_radio(self):
        self.parity("<input value = '3' id = 'memberSystemRadio3'>", 3)

    def test_pnr(self):
        self.parity(PNR.replace('TEST1234', 'T&amp;2'), 4)

    def test_error(self):
        self.parity(ERROR, 2)

    def test_multiple_errors(self):
        self.parity(ERROR * 2, 4)

    def test_nested_error(self):
        self.parity(ERROR.replace('測試', '<b>測試</b>'), 3)

    def test_multiple_classes(self):
        self.parity(S2.replace('result-item', 'selected result-item'), 2)

    def test_nested_pnr(self):
        self.parity(PNR.replace("TEST1234", "<b>TEST1234</b>"), 4)

    def test_missing_price(self):
        self.parity("<p class='pnr-code'><span>XYZ</span></p>", 4)

    def test_broken_form(self):
        self.assertTrue(t._page("<img id='BookingS1Form_homeCaptcha_passCode'", 1)[0])

    def test_comment_not_success(self):
        self.assertFalse(t._page("<!--" + PNR + "-->", 4)[1][0])

    def test_ambiguous_pnr(self):
        self.assertFalse(t._page(PNR * 2, 4)[1][0])

    def test_script_not_train(self):
        self.parity("<script>" + S2 + "</script>" + S2, 2)

    def test_script_not_pnr(self):
        self.assertFalse(t._page("<script>" + PNR + "</script>", 4)[1][0])

    def test_train_entities(self):
        self.parity(S2.replace("T0", "T&amp;0"), 2)

    def test_blank_train(self):
        self.assertEqual(t._page('<label class="result-item"></label>', 2)[1], [])


class Booking(Offline):
    def test_success(self):
        result = t.book_once(*ARGS)
        self.assertEqual((result.success, result.outcome, result.pnr), (True, "SUCCESS", "TEST1234"))
        self.assertTrue(self.session.closed.is_set())

    def test_no_cookie(self):
        self.session.cookies.clear()
        self.assertFalse(t.book_once(*ARGS).success)
        self.assertTrue(self.session.closed.is_set())

    def test_download_timeout(self):
        self.session.get = Mock(side_effect=TimeoutError)
        self.assertEqual(t.book_once(*ARGS).outcome, "FAILED")
        self.assertTrue(self.session.closed.is_set())

    def test_failed_search(self):
        self.session.train = ERROR
        self.assertEqual(t.book_once(*ARGS).error, "測試 & 錯誤")
        self.assertEqual(len(self.session.posts), 1)

    def test_bad_train(self):
        self.session.train = S2.replace('querycode=', 'missing=')
        self.assertFalse(t.book_once(*ARGS).success)

    def test_no_confirmation_page(self):
        self.session.confirm = "<html>maintenance</html>"
        self.assertFalse(t.book_once(*ARGS).success)
        self.assertEqual(len(self.session.posts), 2)

    def test_range(self):
        self.assertTrue(t.book_once(*ARGS, train_filter_range=(490, 490)).success)
        self.assertIn("T2", self.session.posts[1][1].values())

    def test_outside_range(self):
        self.assertFalse(t.book_once(*ARGS, train_filter_range=(1, 2)).success)
        self.assertEqual(len(self.session.posts), 1)

    def test_empty(self):
        self.session.final = PNR.replace("TEST1234", "  ")
        self.assertEqual(t.book_once(*ARGS).outcome, "UNKNOWN")

    def test_unclear(self):
        self.session.final = "maintenance"
        self.assertEqual(t.book_once(*ARGS).outcome, "UNKNOWN")

    def test_conflict(self):
        self.session.final += ERROR
        self.assertEqual(t.book_once(*ARGS).outcome, "UNKNOWN")

    def test_timeout_no_retry(self):
        self.session.final = TimeoutError()
        with self.assertRaises(SystemExit):
            self.cli("book", *CLI)
        self.assertEqual(self.new.call_count, 1)
        self.assertTrue(self.session.closed.is_set())

    def test_cancel_close(self):
        stop = threading.Event()
        stop.set()
        self.assertFalse(t.book_once(*ARGS, cancelled=stop).success)
        self.assertFalse(self.session.posts)
        self.assertTrue(self.session.closed.is_set())

    def test_redirect_only_get(self):
        redirect = self.session.response("")
        redirect.status_code = 303
        redirect.headers = {"Location": "/IMINT/result"}
        self.session.post = Mock(side_effect=[self.session.response(S2), self.session.response(S3), redirect])
        self.session.get = Mock(side_effect=[self.session.response(S1), self.session.response(""), self.session.response(PNR)])
        self.assertTrue(t.book_once(*ARGS).success)
        self.assertFalse(self.session.post.call_args.kwargs["allow_redirects"])
        self.assertEqual(self.session.get.call_args.args[0], t.BASE_URL + "/IMINT/result")

    def test_redirect_no_replay(self):
        redirect = self.session.response("")
        redirect.status_code = 307
        self.session.post = Mock(side_effect=[self.session.response(S2), self.session.response(S3), redirect])
        self.assertEqual(t.book_once(*ARGS).outcome, "UNKNOWN")
        self.assertEqual(self.session.post.call_count, 3)
        self.assertFalse(self.session.post.call_args.kwargs["allow_redirects"])

    def test_cleanup_error_preserves_success(self):
        self.session.close = Mock(side_effect=OSError)
        self.assertTrue(t.book_once(*ARGS).success)


class Rush(Offline):
    def test_race(self):
        sessions = [Session() for _ in range(5)]
        barrier = threading.Barrier(5, timeout=3)
        for session in sessions:
            def post(url, original=session.post, **kw):
                if url == t.CONFIRM_TRAIN:
                    barrier.wait()
                return original(url, **kw)
            session.post = post
        self.new.side_effect = sessions
        self.assertTrue(t.rush_book(*ARGS, concurrent=5, max_retry=1).success)
        self.assertTrue(all(s.closed.wait(2) for s in sessions))
        self.assertEqual(sum(url == t.CONFIRM_TICKET for s in sessions for url, _ in s.posts), 1)

    def test_slow_sibling(self):
        slow = Session()
        started, release = threading.Event(), threading.Event()
        def block(*args, **kwargs):
            started.set()
            release.wait(3)
            raise TimeoutError
        slow.get = block
        self.new.side_effect = [slow, self.session]
        self.solve.side_effect = lambda data: started.wait(1) and ("2345", 0.9)
        try:
            self.assertTrue(t.rush_book(*ARGS, concurrent=2, max_retry=1).success)
            self.assertFalse(slow.closed.is_set())
        finally:
            release.set()
        self.assertTrue(slow.closed.wait(2))

    def test_dropped_confirmation(self):
        self.session.final = ConnectionError()
        self.assertEqual(t.rush_book(*ARGS, concurrent=1).outcome, "UNKNOWN")
        self.assertEqual(self.new.call_count, 1)

    def test_rejection_consumes_claim(self):
        self.session.final = ERROR
        self.assertIsNone(t.rush_book(*ARGS, concurrent=1))
        self.assertEqual(self.new.call_count, 1)

    def test_clock(self):
        clock = Clock()
        ready = threading.Event()
        events = []
        def solve(data):
            events.append(clock.now)
            ready.set()
            return "2345", 0.9
        self.solve.side_effect = solve
        def sleep(seconds):
            if clock.now >= 12:
                self.assertTrue(ready.wait(2))
            clock.now += seconds
        clock.sleep = sleep
        original = self.session.post
        def post(*args, **kw):
            events.append(clock.now)
            return original(*args, **kw)
        self.session.post = post
        target = t.datetime.fromtimestamp(20, t.TW_TZ)
        t.rush_book(*ARGS, concurrent=1, max_retry=1, target_time=target, clock=clock)
        self.assertEqual(events, [12, 20, 20, 20])

    def test_midnight(self):
        self.assertEqual(str(t._target("2030/04/01")), "2030-03-04 00:00:00+08:00")


class OCR(unittest.TestCase):
    def test_thread_safe_init(self):
        import onnxruntime as ort
        with patch.object(t, "_onnx_session", None), patch.object(t, "_input_name", None), \
                patch.object(ort, "InferenceSession") as ctor:
            ctor.return_value.get_inputs.return_value = [SimpleNamespace(name="tensor")]
            with ThreadPoolExecutor(8) as pool:
                sessions = list(pool.map(lambda _: t._get_onnx_session(), range(30)))
            self.assertTrue(all(x is ctor.return_value for x in sessions))
            ctor.assert_called_once()
            ctor.return_value.run.assert_called_once()
            self.assertEqual(t._input_name, "tensor")

    def test_length_and_repetition(self):
        f = io.BytesIO()
        Image.new("RGB", (160, 50)).save(f, "JPEG")
        with patch.object(t, "_get_onnx_session") as model:
            for ids, expected in [([1, 1, 2, 3, 4], "2345"), ([1, 0, 1, 2, 3], "2234"),
                                  ([1, 2, 3], None), ([1, 2, 3, 4, 5], None)]:
                model.return_value.run.return_value = [np.eye(25)[[ids]]]
                self.assertEqual(t._preprocess_captcha_for_model(f.getvalue()), expected)

    def test_headless(self):
        with patch.object(sys, "stdin", io.StringIO()), patch("builtins.input") as prompt, \
                patch.object(t, "_preprocess_captcha_with_confidence", return_value=(None, 0.0)), redirect_stdout(io.StringIO()):
            run = t._OCRRun()
            for _ in range(6):
                self.assertIsNone(run.solve(b""))
            self.assertIsNone(run.solve(b"", True))
            prompt.assert_not_called()
            self.assertEqual(t._OCRRun().failures, 0)

    def test_eof_cleanup(self):
        out = io.StringIO()
        with patch.object(sys, "stdin", Mock(isatty=lambda: True)), patch("subprocess.Popen"), \
                patch("builtins.input", side_effect=EOFError), redirect_stdout(out):
            for _ in range(2):
                self.assertIsNone(t._manual_captcha(b""))
        paths = [line.split(": ")[1] for line in out.getvalue().splitlines()]
        self.assertEqual(len(set(paths)), 2)
        self.assertFalse(any(Path(p).exists() for p in paths))


class Monitor(Offline):
    def test_ttl(self):
        self.assertFalse(t.book_once(*ARGS, poll_at=21, clock=Clock()).success)
        self.assertFalse(self.session.posts)
        self.assertTrue(self.session.closed.is_set())

    def test_generations(self):
        clock = Clock()
        sessions = [Session(), Session()]
        sessions[0].train = ERROR
        starts = []
        def make():
            starts.append(clock.now)
            return sessions[len(starts)-1]
        self.new.side_effect = make
        self.cli_args = dict(zip(("from_station","to_station","date","time_val","adult","personal_id","phone","email"), ARGS))
        self.assertTrue(t._monitor_loop(self.cli_args, 60, 60, clock=clock).success)
        self.assertEqual(starts, [0, 52])
        self.assertEqual(clock.now, 60)
        self.assertTrue(all(s.closed.is_set() for s in sessions))

    def test_unknown_stops(self):
        self.session.final = TimeoutError()
        self.cli("monitor", *CLI)
        self.assertEqual(self.new.call_count, 1)

    def test_backoff(self):
        clock = Clock()
        failures = [t.BookingResult(False, error="驗證碼錯誤")] * 6
        with patch.object(t, "book_once", side_effect=failures + [t.BookingResult(True)]):
            t._monitor_loop({}, clock=clock)
        self.assertEqual(clock.now, 2+4+8+16+30+30-8)

    def test_manual(self):
        with patch.object(t, "_manual_captcha", return_value="2345") as prompt, \
                patch.object(sys, "stdin", Mock(isatty=lambda: True)):
            self.cli("monitor", *CLI, "--manual-captcha")
            prompt.assert_called_once()
            self.solve.assert_not_called()


class CLIConfig(Offline):
    def invalid(self, *args):
        with self.assertRaises(SystemExit) as exc, redirect_stdout(self.out):
            self.cli(*args)
        self.assertTrue(exc.exception.code)
        self.new.assert_not_called()

    def test_stations(self):
        self.cli("stations")
        self.assertIn("左營", self.out.getvalue())

    def test_same_station(self):
        self.invalid("book", *CLI, "--to", "台北")

    def test_unknown_station(self):
        self.invalid("book", *CLI, "--to", "其他")

    def test_date(self):
        self.invalid("book", *CLI, "--date", "2030/02/29")

    def test_time(self):
        self.invalid("book", *CLI, "--time", "24:00")

    def test_adult(self):
        self.invalid("book", *CLI, "--adult", "0")

    def test_range(self):
        self.invalid("monitor", *CLI, "--time-range", "09:00-08:00")

    def test_bad_range(self):
        self.invalid("monitor", *CLI, "--time-range", "08:00")

    def test_interval(self):
        self.invalid("monitor", *CLI, "--interval-min", "100")

    def test_concurrent(self):
        self.invalid("book", *CLI, "--concurrent", "0")

    def test_target_default(self):
        with patch.object(t, "rush_book", return_value=t.BookingResult(True)) as rush:
            self.cli("book", *CLI, "--wait")
            kw = rush.call_args.kwargs
            self.assertEqual((kw["concurrent"], kw["max_retry"], kw["prewarm_seconds"]), (3, 10, 8))

    def test_target_override(self):
        with patch.object(t, "rush_book", return_value=t.BookingResult(True)) as rush:
            self.cli("book", *CLI, "--target-time", "2030/03/01 10:15:00", "--prewarm-seconds", "6")
            self.assertEqual(rush.call_args.kwargs["target_time"].hour, 10)
            self.assertEqual(rush.call_args.kwargs["prewarm_seconds"], 6)

    def test_config(self):
        self.cli("config", "set", "--id", "dummy", "--phone", "hiddenphone", "--email", "hiddenemail")
        self.cli("config", "show")
        self.assertEqual(Path(t.CONFIG_PATH).stat().st_mode & 0o777, 0o600)
        self.assertEqual(set(t._load_config()), {"id", "phone", "email"})
        self.assertNotIn("hidden", self.out.getvalue())
        self.cli("config", "clear")
        self.assertFalse(Path(t.CONFIG_PATH).exists())

    def test_config_atomic(self):
        t._save_config({"id": "before"})
        with self.assertRaises(TypeError):
            t._save_config({"id": object()})
        self.assertEqual(t._load_config(), {"id": "before"})

    def test_precedence(self):
        t._save_config({"id": "file"})
        os.environ.update(THSR_ID="env", THSR_PHONE="phone", THSR_EMAIL="mail")
        self.cli("book", *CLI[:-2])
        data = self.session.posts[-1][1]
        self.assertEqual((data["dummyId"], data["dummyPhone"], data["email"]), ("env", "phone", "mail"))
        self.cli("book", *CLI)
        self.assertEqual(self.session.posts[-1][1]["dummyId"], "test")

    def test_test_exit(self):
        self.session.get = Mock(side_effect=TimeoutError)
        with self.assertRaises(SystemExit) as exc:
            self.cli("test")
        self.assertTrue(exc.exception.code)
        self.assertTrue(self.session.closed.is_set())

    def test_line_warning(self):
        self.cli("book", *CLI, "--line-token", "unused")
        self.assertIn("2025-03-31", self.out.getvalue())
        self.post.assert_not_called()

    def test_notification_failure(self):
        os.environ.update(THSR_WEBHOOK_URL="https://discord.com/test", THSR_TELEGRAM_TOKEN="fake",
                          THSR_TELEGRAM_CHAT_ID="chat")
        self.post.side_effect = TimeoutError("sensitive")
        self.cli("book", *CLI)
        self.assertEqual(self.post.call_count, 2)
        self.assertIn("content", self.post.call_args_list[0].kwargs["json"])
        self.assertNotIn("sensitive", self.out.getvalue())

    def test_webhook(self):
        self.cli("book", *CLI, "--webhook-url", "https://example.invalid")
        self.assertIn("text", self.post.call_args.kwargs["json"])

    def test_compose(self):
        compose = (ROOT / "docker-compose.yml").read_text()
        self.assertIn("restart: on-failure", compose)
        self.assertNotIn("--id", compose)
        self.assertNotIn("--phone", compose)
        self.assertNotIn("--email", compose)
        self.assertIn(".env", (ROOT / ".dockerignore").read_text().splitlines())
        self.assertIn('ENTRYPOINT ["python", "thsr.py"]', (ROOT / "Dockerfile").read_text())


class ClockSync(Offline):
    def test_midpoint(self):
        clock = Clock()
        def head(*args, **kwargs):
            clock.now += 2
            return SimpleNamespace(headers={"Date": "Thu, 01 Jan 1970 00:00:05 GMT"})
        probe = Mock(head=head)
        self.assertEqual(t._server_offset(probe, clock), 4)
        probe.get.assert_not_called()

    def test_fallback_get(self):
        probe = Mock()
        probe.head.return_value.headers = {}
        probe.get.return_value.headers = {"Date": "Thu, 01 Jan 1970 00:00:07 GMT"}
        self.assertEqual(t._server_offset(probe, Clock()), 7)
        probe.get.assert_called_once()

    def test_bad_clock(self):
        probe = Mock()
        for date in ("invalid", None):
            probe.head.return_value.headers = {"Date": date}
            probe.get.return_value.headers = {}
            self.assertEqual(t._server_offset(probe, Clock()), 0)
        probe.head.side_effect = TimeoutError
        self.assertEqual(t._server_offset(probe, Clock()), 0)

    def test_target_shift(self):
        clock, probe = Clock(), Mock()
        probe.head.return_value.headers = {"Date": "Thu, 01 Jan 1970 00:00:02 GMT"}
        target = t.datetime.fromtimestamp(20, t.TW_TZ)
        t.rush_book(*ARGS, concurrent=1, clock=clock, target_time=target, sync_session=probe, verbose=True)
        self.assertEqual(clock.now, 18)
        self.assertIn("+2.000", self.out.getvalue())

    def test_skip_sync(self):
        with patch.object(t, "_server_offset") as sync:
            self.cli("book", *CLI, "--wait", "--target-time", "2000/01/01 00:00:00",
                     "--concurrent", "1", "--no-sync-clock")
            sync.assert_not_called()

    def test_probe_closed(self):
        probe = Session()
        probe.head = Mock(side_effect=TimeoutError)
        self.new.side_effect = [probe, self.session]
        self.cli("book", *CLI, "--target-time", "2000/01/01 00:00:00", "--concurrent", "1")
        self.assertTrue(probe.closed.is_set())
        self.assertTrue(self.session.closed.is_set())


class Confidence(Offline):
    def test_refresh_all_fields(self):
        self.solve.side_effect = [("2345", .2), ("3456", .3), ("4567", .5)]
        pages_seen = []
        def get(url, **kw):
            if url == t.BOOKING_PAGE:
                i = len(pages_seen) + 1
                self.session.cookies["JSESSIONID"] = f"session{i}"
                return self.session.response(S1.replace('value="1" checked', f'value="{i}" checked')
                                             .replace('value="0" selected', f'value="{i}" selected')
                                             .replace('/captcha', f'/captcha{i}'))
            pages_seen.append(url)
            return self.session.response("")
        self.session.get = get
        self.assertTrue(t.book_once(*ARGS).success)
        url, form = self.session.posts[0]
        self.assertIn("session3", url)
        self.assertEqual((form["bookingMethod"], form["tripCon:typesoftrip"], form["homeCaptcha:securityCode"]),
                         ("3", "3", "4567"))
        self.assertEqual(pages_seen, [t.BASE_URL + f"/IMINT/captcha{i}" for i in (1, 2, 3)])
        self.new.assert_called_once()

    def test_reject_all(self):
        self.solve.return_value = ("2345", .49)
        self.assertFalse(t.book_once(*ARGS).success)
        self.assertEqual(self.solve.call_count, 3)
        self.assertFalse(self.session.posts)
        self.assertTrue(self.session.closed.is_set())

    def test_gate_disabled(self):
        self.solve.return_value = ("2345", 0)
        self.cli("book", *CLI, "--min-captcha-confidence", "0")
        self.solve.assert_called_once()

    def test_invalid_threshold(self):
        for value in ("nan", "1.1", "-0.1"):
            with self.assertRaises(SystemExit):
                self.cli("book", *CLI, "--min-captcha-confidence", value)
        self.new.assert_not_called()


class ConfidenceMath(unittest.TestCase):
    def test_min_of_run_maxima(self):
        buf = io.BytesIO()
        Image.new("RGB", (160, 50)).save(buf, "JPEG")
        pred = np.zeros((1, 8, 25))
        pred[0, range(8), [1, 1, 0, 1, 2, 2, 3, 24]] = [.1, .9, .01, .8, .4, .7, .95, .1]
        with patch.object(t, "_get_onnx_session") as model:
            model.return_value.run.return_value = [pred]
            self.assertEqual(t._preprocess_captcha_with_confidence(buf.getvalue()), ("2234", .7))
            self.assertEqual(t._preprocess_captcha_for_model(buf.getvalue()), "2234")


class Polling(Offline):
    def interval(self, hhmm, **opts):
        clock = Clock()
        clock.now = t.datetime.strptime("2030-01-01 " + hhmm, "%Y-%m-%d %H:%M").replace(tzinfo=t.TW_TZ).timestamp()
        with patch.object(t, "book_once", side_effect=[t.BookingResult(False), t.BookingResult(True)]), \
                patch.object(t.random, "uniform", return_value=12) as delay:
            t._monitor_loop({}, clock=clock, **opts)
            return delay.call_args.args

    def test_peak_boundaries(self):
        self.assertEqual(self.interval("00:00"), (10, 20))
        self.assertEqual(self.interval("01:30"), (10, 20))
        self.assertEqual(self.interval("02:59"), (10, 20))
        self.assertEqual(self.interval("03:00"), (30, 90))
        self.assertEqual(self.interval("23:59"), (30, 90))

    def test_peak_custom_and_overnight_window(self):
        self.assertEqual(self.interval("00:45", peak_window=(60, 180)), (30, 90))
        self.assertEqual(self.interval("01:00", peak_window=(60, 180)), (10, 20))
        self.assertEqual(self.interval("02:59", peak_window=(60, 180)), (10, 20))
        self.assertEqual(self.interval("23:45", peak_window=(23 * 60 + 30, 150)), (10, 20))
        self.assertEqual(self.interval("02:29", peak_window=(23 * 60 + 30, 150)), (10, 20))
        self.assertEqual(self.interval("02:30", peak_window=(23 * 60 + 30, 150)), (30, 90))

    def test_peak_opt_out(self):
        self.assertEqual(self.interval("01:15", peak_boost=False), (30, 90))

    def test_peak_minimum(self):
        self.assertEqual(self.interval("01:01", interval_min=5, interval_max=15), (5, 15))

    def test_peak_cli(self):
        with patch.object(t, "_monitor_loop") as monitor:
            self.cli("monitor", *CLI, "--no-peak-boost", "--peak-window", "01:00-03:00",
                     "--peak-interval-min", "3", "--peak-interval-max", "7")
            self.assertEqual(
                monitor.call_args.kwargs,
                dict(peak_boost=False, peak_interval_min=3, peak_interval_max=7, peak_window=(60, 180)),
            )

    def test_peak_window_invalid(self):
        with self.assertRaises(SystemExit):
            self.cli("monitor", *CLI, "--peak-window", "01:00-01:00")

    def test_rotation(self):
        booking = dict(train_filter_range=(360, 720), time_val="600A")
        with patch.object(t, "book_once", side_effect=[t.BookingResult(False)]*4+[t.BookingResult(True)]) as fn:
            t._monitor_loop(booking, clock=Clock())
        self.assertEqual([c.kwargs["time_val"] for c in fn.call_args_list], ["600A","800A","1000A","1200N","600A"])
        self.assertTrue(all(c.kwargs["train_filter_range"] == (360,720) for c in fn.call_args_list))

    def test_slots(self):
        self.assertEqual(t._slots((360,480)), ["600A"])
        self.assertEqual(t._slots((360,481)), ["600A","800A"])
        self.assertEqual(t._slots((1,241)), ["1201A","1230A","600A"])


class BookingOptions(Offline):
    def test_ticket_payload(self):
        self.cli("book", *CLI, "--adult", "0", "--child", "1", "--disabled", "2",
                 "--senior", "3", "--student", "4", "--cabin", "business")
        form = self.session.posts[0][1]
        self.assertEqual(form["trainCon:trainRadioGroup"], "1")
        self.assertEqual([form[f"ticketPanel:rows:{i}:ticketAmount"] for i in range(5)],
                         ["0F","1H","2W","3E","4P"])

    def test_invalid_options(self):
        for flags in [["--child", "-1"], ["--adult", "11"], ["--student", "10"], ["--train-no", "12,x"],
                      ["--train-no", "12,"]]:
            with self.assertRaises(SystemExit):
                self.cli("book", *CLI, *flags)
        self.new.assert_not_called()

    def test_direct_filter(self):
        self.cli("book", *CLI, "--train-no", "600,603", "--time-range", "08:05-08:15")
        self.assertIn("T3", self.session.posts[1][1].values())

    def test_rush_filter(self):
        self.cli("book", *CLI, "--train-no", "600,603", "--time-range", "08:05-08:15",
                 "--target-time", "2000/01/01 00:00:00", "--no-sync-clock", "--concurrent", "1")
        self.assertIn("T3", self.session.posts[1][1].values())

    def test_monitor_filter(self):
        self.cli("monitor", *CLI, "--train-no", "0602")
        self.assertIn("T2", self.session.posts[1][1].values())

    def test_no_match(self):
        self.assertFalse(t.book_once(*ARGS, train_no="600", train_filter_range=(481, 720)).success)
        self.assertEqual(len(self.session.posts), 1)

    def test_profile(self):
        os.environ["THSR_IMPERSONATE"] = "chrome120"
        self.cli("test", "-v")
        self.new.assert_called_with("chrome120")
        self.cli("book", *CLI, "--impersonate", "chrome142", "--verbose")
        self.new.assert_called_with("chrome142")
        for field in ("chrome142", "HTTP 200", "ms", "0.900"):
            self.assertIn(field, self.out.getvalue())

    def test_private_debug(self):
        self.session.final = TimeoutError("sensitive-cookie secret-token private@example.invalid")
        with self.assertRaises(SystemExit):
            self.cli("book", *CLI, "-v", "--phone", "sensitive-phone", "--telegram-token", "secret-token")
        self.assertIn("TimeoutError", self.out.getvalue())
        self.assertNotRegex(self.out.getvalue(), "sensitive|secret-token|private@")


class History(Offline):
    def test_private_history(self):
        self.cli("book", *CLI, "--id", "private-id", "--phone", "private-phone", "--email", "private-email")
        path = Path(t.HISTORY_PATH)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn("private", path.read_text())
        record, = t._history()
        self.assertEqual(set(record), {"timestamp","pnr","detail","route","date"})
        self.assertEqual(record["route"], "台北→左營")
        self.out.truncate(0)
        self.cli("history")
        self.assertIn("TEST1234", self.out.getvalue())
        self.cli("history", "--clear")
        self.assertEqual(t._history(), [])

    def test_concurrent_writers(self):
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(t._history, [{"pnr":str(i)} for i in range(12)]))
        self.assertEqual({r["pnr"] for r in t._history()}, {str(i) for i in range(12)})

    def test_unknown_not_saved(self):
        self.session.final = TimeoutError()
        self.assertEqual(t.book_once(*ARGS).outcome, "UNKNOWN")
        self.assertFalse(Path(t.HISTORY_PATH).exists())

    def test_corrupt_preserved(self):
        path = Path(t.HISTORY_PATH)
        path.write_text("invalid")
        self.assertTrue(t.book_once(*ARGS).success)
        self.assertEqual(path.read_text(), "invalid")

    def test_desktop_argv(self):
        with patch.object(sys, "platform", "darwin"):
            t._desktop_notify('quote" & newline\n')
        argv = self.desktop.call_args.args[0]
        self.assertEqual(argv[-1], 'quote" & newline\n')
        self.assertNotIn("quote", argv[2])
        self.assertFalse(self.desktop.call_args.kwargs.get("shell"))

    def test_disable_desktop(self):
        with patch.object(sys, "platform", "darwin"):
            self.cli("book", *CLI, "--no-desktop-notify")
        self.desktop.assert_not_called()

    def test_desktop_failure(self):
        self.desktop.side_effect = OSError
        with patch.object(sys, "platform", "darwin"):
            self.cli("book", *CLI)
        self.assertEqual(len(t._history()), 1)
        self.assertEqual(self.new.call_count, 1)
