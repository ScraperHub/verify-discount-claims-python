# Sale evidence log

A Python script that records an Amazon product's price, seller and screenshot with the
[Crawlbase Crawling API](https://crawlbase.com/docs/crawling-api), then checks whether an
advertised "was" price showed up in the 30 days before a sale.

`final/` holds the complete code, and `steps/` follows the blog post one section at a time.

The script gathers evidence. It is not legal advice.

## Requirements

- Python 3.10 or newer
- A [Crawlbase](https://crawlbase.com/) account and your Normal token

## Setup

Run these from this folder.

### macOS and Linux

```bash
python3 -m venv .venv
.venv/bin/pip install -r final/requirements.txt
cp .env.example .env
```

On Ubuntu or Debian, install `python3-venv` first if the first command fails.

### Windows (PowerShell)

```powershell
python -m venv .venv
.venv\Scripts\pip install -r final\requirements.txt
Copy-Item .env.example .env
```

Then open `.env` and fill in your token. Keep the quotes.

## Choose your products

Edit `final/products.json`:

```json
[
  {
    "asin": "B09B8V1LZ3",
    "seller": "Amazon.com",
    "was_price": 79.99,
    "sale_start": "2027-01-12"
  }
]
```

- `asin` is the product ID in the page address, after `/dp/`.
- `seller` must match the name `collect` prints. Capitals don't matter.
- `was_price` is the crossed-out price, in US dollars.
- `sale_start` is the day the sale began, or the day you expect it to.

## How to run

- `check --sample` tests invented records. It needs no token.
- `collect` adds one dated record per product to `final/evidence.jsonl` and saves the
  screenshot in `final/screenshots/`. Each product costs one rendered request with a screenshot.
- `check` prints a verdict for each product. It needs no token.

### macOS and Linux

```bash
.venv/bin/python final/evidence.py check --sample
set -a; . ./.env; set +a
.venv/bin/python final/evidence.py collect
.venv/bin/python final/evidence.py check
```

### Windows (PowerShell)

```powershell
.venv\Scripts\python final\evidence.py check --sample
Get-Content .env | ForEach-Object { if ($_ -match "^(\w+)='(.*)'$") { Set-Item "env:$($Matches[1])" $Matches[2] } }
.venv\Scripts\python final\evidence.py collect
.venv\Scripts\python final\evidence.py check
```

`collect` exits with status 1 if any product had a problem. The record is still written,
with the reason under `errors`.

## Run it every day

A day with no successful record doesn't count, so run `collect` twice a day. On macOS or
Linux, add this with `crontab -e`, using your own path:

```text
0 9,21 * * * cd /path/to/this/folder && set -a && . ./.env && set +a && .venv/bin/python final/evidence.py collect >> collect.log 2>&1
```

On Windows, use Task Scheduler to run the PowerShell commands above.

## Tests

The tests mock every network call, so they spend no credits.

```bash
.venv/bin/python -m unittest discover -s tests
```

On Windows, use `.venv\Scripts\python`.

## Copyright

Copyright (c) 2026 Crawlbase. Released under the [MIT License](LICENSE.txt).
