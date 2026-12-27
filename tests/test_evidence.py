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
LINK = "https://example.com/shot.jpg"
STEPS = {
    1: "steps/01-offers",
    2: "steps/02-screenshot",
    3: "steps/03-record",
    4: "steps/04-verdict",
    5: "final",
}
PRODUCT = {"asin": "B000TEST00", "seller": "Amazon.com", "was_price": 79.99, "sale_start": "2027-01-12"}
OFFERS = {
    "offers": [
        {"price": "$49.99", "condition": "New", "seller": "Amazon.com"},
        {"price": "$52.00", "condition": "New", "seller": "Other Shop"},
        {"price": "$19.99", "condition": "Used - Good", "seller": "Amazon.com"},
    ]
}


def load(number):
    path = CODE / STEPS[number] / "evidence.py"
    spec = importlib.util.spec_from_file_location(f"evidence_{number}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Reply:
    def __init__(self, status=200, headers=None, body=None, content=b""):
        self.status_code = status
        self.headers = headers or {}
        self.body = body
        self.content = content

    def json(self):
        if self.body is None:
            raise ValueError("not JSON")
        return self.body


def fake_get(offers=None, page=None, image=None):
    """Stand in for requests.get. Pass a Reply or an exception to override any call."""
    offers = offers or Reply(headers={"cb_status": "200"}, body=OFFERS)
    page = page or Reply(headers={"cb_status": "200", "screenshot_url": LINK, "rid": "RID123"})
    image = image or Reply(content=JPEG)

    def get(url, params=None, timeout=None):
        if params is None:
            result = image
        elif "scraper" in params:
            result = offers
        else:
            result = page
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


class Offers(Case):
    def test_keeps_new_offers_from_the_named_seller(self):
        for number in STEPS:
            with self.subTest(STEPS[number]):
                module = self.module(number)
                with mock.patch.object(module.requests, "get", fake_get()):
                    price, rivals = module.fetch_offers("B000TEST00", "amazon.com")
                self.assertEqual(price, 4999)  # not the cheaper used offer
                self.assertEqual(rivals, [{"seller": "Other Shop", "price": 5200}])

    def test_accepts_a_wrapped_body(self):
        module = self.module(5)
        reply = Reply(body={"original_status": 200, "body": OFFERS})
        with mock.patch.object(module.requests, "get", fake_get(offers=reply)):
            self.assertEqual(module.fetch_offers("B000TEST00", "Amazon.com")[0], 4999)

    def test_prices(self):
        module = self.module(5)
        self.assertEqual(module.to_cents("$1,299.99"), 129999)
        self.assertEqual(module.to_cents("$80"), 8000)
        for bad in (None, "", "EUR 49,99", "$49.99 - $59.99", "Currently unavailable"):
            self.assertIsNone(module.to_cents(bad), bad)

    def test_api_failures_are_reported_without_the_token(self):
        failures = {
            "HTTP 500": Reply(status=500),
            "cb_status 520": Reply(headers={"cb_status": "520"}),
            "ConnectionError": requests.ConnectionError(f"https://api.crawlbase.com/?token={TOKEN}"),
            "not JSON": Reply(),
            "no offers": Reply(body={"offers": []}),
        }
        for number in STEPS:
            for expected, reply in failures.items():
                with self.subTest(STEPS[number], failure=expected):
                    module = self.module(number)
                    code, out = self.run_command(module, ["collect"], fake_get(offers=reply))
                    self.assertEqual(code, 1)
                    self.assertIn(expected, out)
                    self.assertNotIn(TOKEN, out)

    def test_missing_token(self):
        for number in STEPS:
            with self.subTest(STEPS[number]), mock.patch.dict(os.environ, {"CRAWLBASE_TOKEN": ""}):
                code, _ = self.run_command(self.module(number), ["collect"])
                self.assertEqual(code, "Set CRAWLBASE_TOKEN first.")


class Screenshot(Case):
    def test_saves_and_hashes_the_jpeg(self):
        for number in (2, 3, 4, 5):
            with self.subTest(STEPS[number]):
                module = self.module(number)
                code, out = self.run_command(module, ["collect"])
                self.assertEqual(code, 0, out)
                saved = sorted((self.folder / "screenshots").glob("*.jpg"))
                self.assertEqual(saved[0].read_bytes(), JPEG)

    def test_screenshot_failures_keep_the_price(self):
        failures = {
            "no screenshot_url": {"page": Reply(headers={"cb_status": "200"})},
            "HTTP 404": {"image": Reply(status=404)},  # an expired link
            "did not return a JPEG": {"image": Reply(content=b"<html>expired</html>")},
            "download failed: Timeout": {"image": requests.Timeout(f"token={TOKEN}")},
            "cb_status 525": {"page": Reply(headers={"cb_status": "525"})},
        }
        for number in (2, 3, 4, 5):
            for expected, replies in failures.items():
                with self.subTest(STEPS[number], failure=expected):
                    module = self.module(number)
                    code, out = self.run_command(module, ["collect"], fake_get(**replies))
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
                self.run_command(module, ["collect"], fake_get(offers=Reply(status=500)))
                self.assertTrue((self.folder / "evidence.jsonl").read_text().startswith(first))
                good, failed = self.records()
                self.assertEqual(good["price"], 4999)
                self.assertEqual(good["was_price"], 7999)
                self.assertEqual(good["rid"], "RID123")
                self.assertEqual(good["sha256"], hashlib.sha256(JPEG).hexdigest())
                self.assertEqual(good["errors"], [])
                self.assertIsNone(failed["price"])
                self.assertTrue(failed["errors"])
                self.assertNotIn(TOKEN, (self.folder / "evidence.jsonl").read_text())

    def test_seller_missing_from_the_offers(self):
        module = self.module(5, products=[{**PRODUCT, "seller": "Nobody"}])
        code, out = self.run_command(module, ["collect"])
        self.assertEqual(code, 1)
        self.assertIn("no new offer with a price from Nobody", out)

    def test_one_bad_product_does_not_stop_the_rest(self):
        module = self.module(5, products=[{**PRODUCT, "seller": "Nobody"}, PRODUCT])
        self.run_command(module, ["collect"])
        self.assertEqual([r["price"] for r in self.records()], [None, 4999])


class Verdict(Case):
    start = date(2027, 1, 12)

    def record(self, days_before, price, **changes):
        day = self.start - timedelta(days=days_before)
        return {"checked_at": f"{day}T09:00:00+00:00", "asin": "B000TEST00",
                "seller": "Amazon.com", "price": price, **changes}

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

    def test_ignores_other_sellers_products_and_missing_prices(self):
        records = [self.record(n, 4999) for n in range(1, 14)]
        records += [
            self.record(14, None),
            self.record(15, 7999, seller="Other Shop"),
            self.record(16, 7999, asin="B000OTHER0"),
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
