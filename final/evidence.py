"""Keep a dated price log and test an advertised "was" price against it."""

import hashlib
import json
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

API = "https://api.crawlbase.com/"
HERE = Path(__file__).resolve().parent
SHOTS = HERE / "screenshots"
LOG = HERE / "evidence.jsonl"
WINDOW_DAYS = 30
MIN_DAYS = 14  # our choice, not a legal standard


def crawl(url, **options):
    params = {"token": os.environ["CRAWLBASE_TOKEN"], "url": url, "format": "json", **options}
    try:
        response = requests.get(API, params=params, timeout=180)  # rendering can be slow
    except requests.RequestException as error:
        # The full message holds the request URL, and the URL holds your token.
        raise RuntimeError(f"request failed: {type(error).__name__}") from None
    try:
        data = response.json()
    except ValueError:
        raise RuntimeError(f"Crawling API returned HTTP {response.status_code} without JSON") from None
    status = data.get("cb_status") or data.get("pc_status")
    original = data.get("original_status")
    if str(status) != "200" or str(original) != "200":
        raise RuntimeError(f"crawl failed: cb_status {status}, original_status {original}")
    return data


def fetch_product(asin, **options):
    return crawl(
        f"https://www.amazon.com/dp/{asin}",
        scraper="amazon-product-details",
        javascript="true",  # render the page, or the price can come back empty
        country="US",
        **options,
    )


def to_cents(text):
    match = re.fullmatch(r"\$([\d,]+)(?:\.(\d\d))?", (text or "").strip())
    if not match:
        return None
    return int(match[1].replace(",", "")) * 100 + int(match[2] or 0)


def save_screenshot(link, name):
    """Download the temporary image and return its SHA-256."""
    if not link:
        raise RuntimeError("no screenshot_url in the response")
    try:
        image = requests.get(link, timeout=90)
    except requests.RequestException as error:
        raise RuntimeError(f"screenshot download failed: {type(error).__name__}") from None
    if image.status_code != 200 or not image.content.startswith(b"\xff\xd8\xff"):
        raise RuntimeError(f"screenshot link did not return a JPEG (HTTP {image.status_code})")
    SHOTS.mkdir(exist_ok=True)
    (SHOTS / name).write_bytes(image.content)
    return hashlib.sha256(image.content).hexdigest()


def same_seller(seen, expected):
    return (seen or "").casefold() == expected.casefold()


def check_product(product):
    asin, seller = product["asin"], product["seller"]
    now = datetime.now(timezone.utc)
    record = {
        "checked_at": now.isoformat(timespec="seconds"),
        "asin": asin,
        "title": None,
        "price": None,
        "sold_by": None,
        "was_price": round(product["was_price"] * 100),
        "sale_start": product["sale_start"],
        "screenshot": None,
        "sha256": None,
        "errors": [],
    }
    try:
        data = fetch_product(asin, screenshot="true")
    except RuntimeError as error:
        record["errors"].append(str(error))
        return record

    body = data.get("body") or {}
    record["title"] = body.get("name")
    record["price"] = to_cents(body.get("price"))
    record["sold_by"] = body.get("merchantInfo")
    if record["price"] is None:
        record["errors"].append("no price in the response")
    elif not same_seller(record["sold_by"], seller):
        record["errors"].append(f"sold by {record['sold_by']}, not {seller}: the verdict skips this one")

    # A lost screenshot doesn't cost you the price.
    name = f"{asin}-{now:%Y%m%dT%H%M%SZ}.jpg"
    try:
        record["sha256"] = save_screenshot(data.get("screenshot_url"), name)
        record["screenshot"] = name
    except RuntimeError as error:
        record["errors"].append(str(error))
    return record


def money(cents):
    return "no price" if cents is None else f"${cents / 100:,.2f}"


def collect():
    if not os.environ.get("CRAWLBASE_TOKEN"):
        sys.exit("Set CRAWLBASE_TOKEN first.")
    failed = False
    for product in json.loads((HERE / "products.json").read_text(encoding="utf-8")):
        record = check_product(product)
        with open(LOG, "a", encoding="utf-8") as log:  # append only
            log.write(json.dumps(record) + "\n")

        print(f"{record['asin']}: {money(record['price'])} sold by {record['sold_by'] or 'unknown'}, "
              f"screenshot {record['screenshot'] or 'missing'}")
        for error in record["errors"]:
            print(f"  {error}")
        failed = failed or bool(record["errors"])
    return 1 if failed else 0


def verdict(product, records):
    start = date.fromisoformat(product["sale_start"])
    claimed = round(product["was_price"] * 100)

    # Only days before the sale count. Prices seen during it prove nothing.
    days = {}
    for record in records:
        day = datetime.fromisoformat(record["checked_at"]).date()
        if (record["asin"] == product["asin"]
                and same_seller(record["sold_by"], product["seller"])
                and record["price"] is not None
                and start - timedelta(days=WINDOW_DAYS) <= day < start):
            days.setdefault(day, []).append(record["price"])

    if len(days) < MIN_DAYS:
        return f"not enough history ({len(days)} of {MIN_DAYS} days needed)"
    seen = sum(max(prices) >= claimed for prices in days.values())
    low = min(min(prices) for prices in days.values())
    label = "was price observed" if seen else "was price not observed"
    return f"{label} ({seen} of {len(days)} days; lowest {money(low)})"


def check(folder):
    products = json.loads((folder / "products.json").read_text(encoding="utf-8"))
    log = folder / LOG.name
    lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    records = [json.loads(line) for line in lines]
    for product in products:
        print(f"{product['asin']}: {verdict(product, records)}")
    return 0


def main():
    if sys.argv[1:] == ["collect"]:
        sys.exit(collect())
    if sys.argv[1:] == ["check"]:
        sys.exit(check(HERE))
    if sys.argv[1:] == ["check", "--sample"]:
        print("SYNTHETIC DATA: invented products and prices")
        sys.exit(check(HERE / "sample"))
    sys.exit("usage: evidence.py collect | check [--sample]")


if __name__ == "__main__":
    main()
