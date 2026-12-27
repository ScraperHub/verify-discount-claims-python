"""Step 2: ask for a screenshot in the same request and save it at once."""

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


def money(cents):
    return "no price" if cents is None else f"${cents / 100:,.2f}"


def collect():
    if not os.environ.get("CRAWLBASE_TOKEN"):
        sys.exit("Set CRAWLBASE_TOKEN first.")
    failed = False
    for product in json.loads((HERE / "products.json").read_text(encoding="utf-8")):
        asin = product["asin"]
        try:
            data = fetch_product(asin, screenshot="true")
        except RuntimeError as error:
            print(f"{asin}: {error}")
            failed = True
            continue
        body = data.get("body") or {}
        price = to_cents(body.get("price"))
        print(f"{asin}: {money(price)} sold by {body.get('merchantInfo') or 'unknown'}")

        # A lost screenshot doesn't cost you the price.
        name = f"{asin}-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.jpg"
        try:
            digest = save_screenshot(data.get("screenshot_url"), name)
            print(f"  saved {name}, sha256 {digest[:12]}...")
        except RuntimeError as error:
            print(f"  {error}")
            failed = True
        failed = failed or price is None
    return 1 if failed else 0


def main():
    if sys.argv[1:] == ["collect"]:
        sys.exit(collect())
    sys.exit("usage: evidence.py collect")


if __name__ == "__main__":
    main()
