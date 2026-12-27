"""Tests for every step and the final script. All network calls are mocked."""

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

import requests

CODE = Path(__file__).resolve().parent.parent
TOKEN = "test-token-do-not-log"
JPEG = b"\xff\xd8\xff\xe0 pretend image bytes"
LINK = f"https://example.com/shot.jpg?token={TOKEN}"
STEPS = {
    1: "steps/01-price",
    2: "steps/02-screenshot",
    3: "steps/03-record",
    4: "steps/04-verdict",
    5: "final",
}
PRODUCT = {"asin": "B000TEST00", "seller": "Amazon.com", "was_price": 79.99, "sale_start": "2027-01-12"}


def load(number):
    path = CODE / STEPS[number] / "evidence.py"
    spec = importlib.util.spec_from_file_location(f"evidence_{number}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Reply:
    def __init__(self, status=200, body=None, content=b""):
        self.status_code = status
        self.body = body
        self.content = content

    def json(self):
        if self.body is None:
            raise ValueError("not JSON")
        return self.body


def page(price="$49.99", sold_by="Amazon.com", link=LINK, status=200, original=200):
    body = {
        "original_status": original,
        "pc_status": status,
        "cb_status": status,
        "screenshot_url": link,
        "body": {"name": "Test speaker", "price": price, "merchantInfo": sold_by},
    }
    return Reply(body=body)


def fake_get(api=None, image=None):
    """Stand in for requests.get. Pass a Reply or an exception to override either call."""
    api = api or page()
    image = image or Reply(content=JPEG)

    def get(url, params=None, timeout=None):
        result = image if params is None else api
        if isinstance(result, Exception):
            raise result
        return result

    return get


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        patch = mock.patch.dict(os.environ, {"CRAWLBASE_TOKEN": TOKEN})
        patch.start()
        self.addCleanup(patch.stop)

    def module(self, number, products=(PRODUCT,)):
        module = load(number)
        (self.folder / "products.json").write_text(json.dumps(list(products)))
        module.HERE = self.folder
        if number >= 2:
            module.SHOTS = self.folder / "screenshots"
        if number >= 3:
            module.LOG = self.folder / "evidence.jsonl"
        return module

    def run_command(self, module, command, get=None):
        out = io.StringIO()
        with mock.patch.object(module.requests, "get", get or fake_get()), contextlib.redirect_stdout(out):
            with mock.patch("sys.argv", ["evidence.py", *command]):
                with self.assertRaises(SystemExit) as stop:
                    module.main()
        return stop.exception.code, out.getvalue()

    def records(self):
        return [json.loads(line) for line in (self.folder / "evidence.jsonl").read_text().splitlines()]


class Request(Case):
    def test_sends_one_rendered_request_per_product(self):
        for number in STEPS:
            with self.subTest(STEPS[number]):
                module = self.module(number)
                get = mock.Mock(side_effect=fake_get())
                self.run_command(module, ["collect"], get)
                calls = [c.kwargs["params"] for c in get.call_args_list if "params" in c.kwargs]
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0]["scraper"], "amazon-product-details")
                self.assertEqual(calls[0]["javascript"], "true")
                self.assertEqual(calls[0].get("screenshot"), None if number == 1 else "true")

    def test_prices(self):
        module = load(5)
        self.assertEqual(module.to_cents("$1,299.99"), 129999)
        self.assertEqual(module.to_cents("$80"), 8000)
        for bad in (None, "", "EUR 49,99", "$49.99 - $59.99", "Currently unavailable"):
            self.assertIsNone(module.to_cents(bad), bad)

    def test_failures_are_reported_without_the_token(self):
        failures = {
            "cb_status 720, original_status 503": page(status=720, original=503),
            "cb_status 200, original_status 302": page(original=302),  # a verification redirect
            "HTTP 200 without JSON": Reply(),
            "ConnectionError": requests.ConnectionError(f"https://api.crawlbase.com/?token={TOKEN}"),
            "no price": page(price=None),
        }
        for number in STEPS:
            for expected, reply in failures.items():
                with self.subTest(STEPS[number], failure=expected):
                    code, out = self.run_command(self.module(number), ["collect"], fake_get(api=reply))
                    self.assertEqual(code, 1)
                    self.assertIn(expected, out)
                    self.assertNotIn(TOKEN, out)

    def test_missing_token(self):
        for number in STEPS:
            with self.subTest(STEPS[number]), mock.patch.dict(os.environ, {"CRAWLBASE_TOKEN": ""}):
                code, _ = self.run_command(self.module(number), ["collect"])
                self.assertEqual(code, "Set CRAWLBASE_TOKEN first.")


class Screenshot(Case):
    def test_saves_the_jpeg(self):
        for number in (2, 3, 4, 5):
            with self.subTest(STEPS[number]):
                code, out = self.run_command(self.module(number), ["collect"])
                self.assertEqual(code, 0, out)
                saved = sorted((self.folder / "screenshots").glob("*.jpg"))
                self.assertEqual(saved[0].read_bytes(), JPEG)

    def test_screenshot_failures_keep_the_price(self):
        failures = {
            "no screenshot_url": {"api": page(link=None)},
            "HTTP 404": {"image": Reply(status=404)},  # an expired link
            "did not return a JPEG": {"image": Reply(content=b"<html>expired</html>")},
            "download failed: Timeout": {"image": requests.Timeout(LINK)},
        }
        for number in (2, 3, 4, 5):
            for expected, replies in failures.items():
                with self.subTest(STEPS[number], failure=expected):
                    code, out = self.run_command(self.module(number), ["collect"], fake_get(**replies))
                    self.assertEqual(code, 1)
                    self.assertIn("$49.99", out)
                    self.assertIn(expected, out)
                    self.assertNotIn(TOKEN, out)
                    self.assertFalse(list(self.folder.glob("screenshots/*.jpg")))


class Record(Case):
    def test_one_line_per_check_and_old_lines_stay(self):
        for number in (3, 4, 5):
            with self.subTest(STEPS[number]):
                (self.folder / "evidence.jsonl").unlink(missing_ok=True)
                module = self.module(number)
                self.run_command(module, ["collect"])
                first = (self.folder / "evidence.jsonl").read_text()
                self.run_command(module, ["collect"], fake_get(api=page(status=525)))
                self.assertTrue((self.folder / "evidence.jsonl").read_text().startswith(first))
                good, failed = self.records()
                self.assertEqual(good["price"], 4999)
                self.assertEqual(good["sold_by"], "Amazon.com")
                self.assertEqual(good["was_price"], 7999)
                self.assertEqual(good["sha256"], hashlib.sha256(JPEG).hexdigest())
                self.assertEqual(good["errors"], [])
                self.assertIsNone(failed["price"])
                self.assertTrue(failed["errors"])
                self.assertNotIn(TOKEN, (self.folder / "evidence.jsonl").read_text())

    def test_another_seller_is_recorded_and_flagged(self):
        code, out = self.run_command(self.module(5), ["collect"], fake_get(api=page(sold_by="Other Shop")))
        self.assertEqual(code, 1)
        self.assertIn("sold by Other Shop, not Amazon.com", out)
        self.assertEqual(self.records()[0]["price"], 4999)

    def test_one_bad_product_does_not_stop_the_rest(self):
        module = self.module(5, products=[PRODUCT, PRODUCT])
        replies = iter([page(status=720), page()])
        def get(url, params=None, timeout=None):
            return Reply(content=JPEG) if params is None else next(replies)
        self.run_command(module, ["collect"], get)
        self.assertEqual([r["price"] for r in self.records()], [None, 4999])


class Verdict(Case):
    start = date(2027, 1, 12)

    def record(self, days_before, price, **changes):
        day = self.start - timedelta(days=days_before)
        return {"checked_at": f"{day}T09:00:00+00:00", "asin": "B000TEST00",
                "sold_by": "Amazon.com", "price": price, **changes}

    def verdict(self, records):
        results = {load(number).verdict(PRODUCT, records) for number in (4, 5)}
        self.assertEqual(len(results), 1)
        return results.pop()

    def test_fourteen_days_are_needed(self):
        thirteen = [self.record(n, 4999) for n in range(1, 14)]
        self.assertEqual(self.verdict(thirteen), "not enough history (13 of 14 days needed)")
        self.assertEqual(self.verdict(thirteen + [self.record(14, 4999)]),
                         "was price not observed (0 of 14 days; lowest $49.99)")

    def test_window_edges(self):
        base = [self.record(n, 4999) for n in range(2, 16)]
        self.assertIn("1 of 15 days", self.verdict(base + [self.record(1, 7999)]))
        self.assertIn("1 of 15 days", self.verdict(base + [self.record(30, 7999)]))
        for outside in (31, 0, -1):  # too old, sale day, during the sale
            self.assertIn("0 of 14 days", self.verdict(base + [self.record(outside, 7999)]), outside)

    def test_two_checks_on_one_day_count_once(self):
        records = [self.record(n, 4999) for n in range(1, 15)] + [self.record(1, 8999), self.record(1, 8999)]
        self.assertEqual(self.verdict(records), "was price observed (1 of 14 days; lowest $49.99)")

    def test_ignores_other_sellers_products_and_missing_values(self):
        records = [self.record(n, 4999) for n in range(1, 14)]
        records += [
            self.record(14, None),
            self.record(15, 7999, sold_by="Other Shop"),
            self.record(16, 7999, asin="B000OTHER0"),
            self.record(17, 7999, sold_by=None),
        ]
        self.assertEqual(self.verdict(records), "not enough history (13 of 14 days needed)")

    def test_check_without_a_log(self):
        for number in (4, 5):
            code, out = self.run_command(self.module(number), ["check"])
            self.assertEqual(code, 0)
            self.assertIn("not enough history (0 of 14 days needed)", out)

    def test_sample_run_needs_no_token_or_network(self):
        module = load(5)
        offline = mock.Mock(side_effect=AssertionError("network used"))
        with mock.patch.dict(os.environ, {}, clear=True):
            code, out = self.run_command(module, ["check", "--sample"], offline)
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines(), [
            "SYNTHETIC DATA: invented products and prices",
            "SAMPLE-A: was price not observed (0 of 20 days; lowest $49.99)",
            "SAMPLE-B: was price observed (18 of 20 days; lowest $69.99)",
            "SAMPLE-C: not enough history (3 of 14 days needed)",
        ])


if __name__ == "__main__":
    unittest.main()
