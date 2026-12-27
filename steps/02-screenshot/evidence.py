"""Step 2: also save a screenshot of the product page and fingerprint it."""

import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import requests

API = "https://api.crawlbase.com/"
HERE = Path(__file__).resolve().parent
SHOTS = HERE / "screenshots"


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


def capture(asin, stamp, result):
    response = crawl(f"https://www.amazon.com/dp/{asin}", screenshot="true", javascript="true")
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
    result["screenshot"] = name
    result["sha256"] = hashlib.sha256(image.content).hexdigest()


def money(cents):
    return "no price" if cents is None else f"${cents / 100:,.2f}"


def collect():
    if not os.environ.get("CRAWLBASE_TOKEN"):
        sys.exit("Set CRAWLBASE_TOKEN first.")
    failed = False
    for product in json.loads((HERE / "products.json").read_text(encoding="utf-8")):
        asin, seller = product["asin"], product["seller"]
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        price, rivals, shot, errors = None, [], {}, []

        # Each call fails on its own, so a lost screenshot doesn't cost you the price.
        try:
            price, rivals = fetch_offers(asin, seller)
        except RuntimeError as error:
            errors.append(str(error))
        try:
            capture(asin, stamp, shot)
        except RuntimeError as error:
            errors.append(str(error))

        print(f"{asin}: {money(price)} from {seller}, {len(rivals)} rival offers, "
              f"screenshot {shot.get('screenshot', 'missing')}")
        for error in errors:
            print(f"  {error}")
        failed = failed or price is None or bool(errors)
    return 1 if failed else 0


def main():
    if sys.argv[1:] == ["collect"]:
        sys.exit(collect())
    sys.exit("usage: evidence.py collect")


if __name__ == "__main__":
    main()
