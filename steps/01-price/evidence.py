"""Step 1: fetch the price and the seller, with no selectors to maintain."""

import json
import os
import re
import sys
from pathlib import Path

import requests

API = "https://api.crawlbase.com/"
HERE = Path(__file__).resolve().parent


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


def money(cents):
    return "no price" if cents is None else f"${cents / 100:,.2f}"


def collect():
    if not os.environ.get("CRAWLBASE_TOKEN"):
        sys.exit("Set CRAWLBASE_TOKEN first.")
    failed = False
    for product in json.loads((HERE / "products.json").read_text(encoding="utf-8")):
        asin = product["asin"]
        try:
            body = fetch_product(asin).get("body") or {}
        except RuntimeError as error:
            print(f"{asin}: {error}")
            failed = True
            continue
        price = to_cents(body.get("price"))
        print(f"{asin}: {money(price)} sold by {body.get('merchantInfo') or 'unknown'}")
        failed = failed or price is None
    return 1 if failed else 0


def main():
    if sys.argv[1:] == ["collect"]:
        sys.exit(collect())
    sys.exit("usage: evidence.py collect")


if __name__ == "__main__":
    main()
