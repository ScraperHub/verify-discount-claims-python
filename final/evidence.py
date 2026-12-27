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
    params = {"token": os.environ["CRAWLBASE_TOKEN"], "url": url, "country": "US", **options}
    try:
        response = requests.get(API, params=params, timeout=90)
    except requests.RequestException as error:
        # The full message holds the request URL, and the URL holds your token.
        raise RuntimeError(f"request failed: {type(error).__name__}") from None
    status = response.headers.get("cb_status") or response.headers.get("pc_status")
    if response.status_code != 200 or status not in (None, "200"):
        raise RuntimeError(f"Crawling API returned HTTP {response.status_code}, cb_status {status}")
    return response


def to_cents(text):
    match = re.fullmatch(r"\$([\d,]+)(?:\.(\d\d))?", (text or "").strip())
    if not match:
        return None
    return int(match[1].replace(",", "")) * 100 + int(match[2] or 0)


def fetch_offers(asin, seller):
    response = crawl(f"https://www.amazon.com/gp/offer-listing/{asin}", scraper="amazon-offer-listing")
    try:
        data = response.json()
    except ValueError:
        raise RuntimeError("the offer response was not JSON") from None
    data = data.get("body", data)
    offers = data.get("offers") if isinstance(data, dict) else None
    if not offers:
        raise RuntimeError("no offers in the response")

    # A cheap used offer must never look like a price cut.
    new = [
        {"seller": offer.get("seller") or "", "price": to_cents(offer.get("price"))}
        for offer in offers
        if (offer.get("condition") or "").lower().startswith("new")
    ]
    own = [o["price"] for o in new if o["seller"].lower() == seller.lower() and o["price"] is not None]
    rivals = [o for o in new if o["seller"].lower() != seller.lower()]
    return min(own, default=None), rivals


def capture(asin, stamp, record):
    response = crawl(
        f"https://www.amazon.com/dp/{asin}",
        screenshot="true",
        javascript="true",
        store="true",  # keeps a copy of the latest page in Cloud Storage
    )
    record["rid"] = response.headers.get("rid")
    link = response.headers.get("screenshot_url")
    if not link:
        raise RuntimeError("no screenshot_url in the response")
    try:
        image = requests.get(link, timeout=90)  # the link expires, so download it now
    except requests.RequestException as error:
        raise RuntimeError(f"screenshot download failed: {type(error).__name__}") from None
    if image.status_code != 200 or not image.content.startswith(b"\xff\xd8\xff"):
        raise RuntimeError(f"screenshot link did not return a JPEG (HTTP {image.status_code})")

    SHOTS.mkdir(exist_ok=True)
    name = f"{asin}-{stamp}.jpg"
    (SHOTS / name).write_bytes(image.content)
    record["screenshot"] = name
    record["sha256"] = hashlib.sha256(image.content).hexdigest()


def check_product(product):
    asin, seller = product["asin"], product["seller"]
    now = datetime.now(timezone.utc)
    record = {
        "checked_at": now.isoformat(timespec="seconds"),
        "asin": asin,
        "seller": seller,
        "was_price": round(product["was_price"] * 100),
        "sale_start": product["sale_start"],
        "price": None,
        "rivals": [],
        "screenshot": None,
        "sha256": None,
        "rid": None,
        "errors": [],
    }
    # Each call fails on its own, so a lost screenshot doesn't cost you the price.
    try:
        record["price"], record["rivals"] = fetch_offers(asin, seller)
        if record["price"] is None:
            record["errors"].append(f"no new offer with a price from {seller}")
    except RuntimeError as error:
        record["errors"].append(str(error))
    try:
        capture(asin, now.strftime("%Y%m%dT%H%M%SZ"), record)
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

        print(f"{record['asin']}: {money(record['price'])} from {record['seller']}, "
              f"{len(record['rivals'])} rival offers, screenshot {record['screenshot'] or 'missing'}")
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
                and record["seller"].lower() == product["seller"].lower()
                and record["price"] is not None
                and start - timedelta(days=WINDOW_DAYS) <= day < start):
            days.setdefault(day, []).append(record["price"])

    if len(days) < MIN_DAYS:
        return f"not enough history ({len(days)} of {MIN_DAYS} days needed)"
    seen = sum(max(prices) >= claimed for prices in days.values())
    low = min(min(prices) for prices in days.values())
    label = "was price observed" if seen else "was price not observed"
    return f"{label} ({seen} of {len(days)} days; lowest {money(low)})"


def check(folder=HERE):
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
        sys.exit(check())
    if sys.argv[1:] == ["check", "--sample"]:
        print("SYNTHETIC DATA: invented products and prices")
        sys.exit(check(HERE / "sample"))
    sys.exit("usage: evidence.py collect | check [--sample]")


if __name__ == "__main__":
    main()
