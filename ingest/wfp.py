"""Pull Indian retail food prices from the UN (HDX / World Food Programme).

Why the UN and not data.gov.in: the Indian government endpoints refuse
connections from non-Indian IPs (api.data.gov.in returns no response at all,
agmarknet returns 403). WFP republishes the same Department of Consumer
Affairs data via FAO GIEWS, on infrastructure that answers from anywhere.

Data licence: CC BY-IGO. Credit "WFP / HDX" wherever the numbers appear.
"""
import csv
import io
import sys
import time

import requests

CKAN = "https://data.humdata.org/api/3/action/package_show"
DATASET = "wfp-food-prices-for-india"
RESOURCE = "India - Food Prices"
TIMEOUT = 120
RETRIES = 3
BACKOFF = 5          # seconds, doubled each attempt: 5, 10, 20

# WFP ships a second header row of HXL tags (#date, #adm1+name, ...) that is
# not data. Anything whose date does not start with a century is dropped.
_CENTURIES = ("19", "20")


def get(url, retries=RETRIES, **kw):
    """GET with a few retries, because a deploy hangs off this call.

    These two requests are the only network the Render build makes, and a
    build that dies on one 502 from HDX leaves the site down until somebody
    notices and clicks redeploy by hand. A gateway error or a dropped
    connection is almost always gone a few seconds later, so retry it.

    A 4xx is not retried: that is a wrong URL or a withdrawn dataset, and
    repeating it just makes the failure slower.
    """
    for attempt in range(retries + 1):
        try:
            r = requests.get(url, timeout=TIMEOUT, **kw)
            if r.status_code < 500:
                r.raise_for_status()
                return r
            last = requests.HTTPError(f"{r.status_code} from {url}", response=r)
        except (requests.Timeout, requests.ConnectionError) as err:
            last = err
        if attempt == retries:
            raise last
        wait = BACKOFF * 2 ** attempt
        print(f"  {last} - retrying in {wait}s "
              f"({attempt + 1}/{retries})", file=sys.stderr)
        time.sleep(wait)


def resolve():
    """Return (csv_url, last_modified) for the India food prices resource.

    last_modified is what the refresh job compares against, so we only
    re-download when WFP has actually published a new month.
    """
    r = get(CKAN, params={"id": DATASET})
    for res in r.json()["result"]["resources"]:
        if res["name"] == RESOURCE:
            return res["url"], res.get("last_modified", "")
    raise LookupError(f"{RESOURCE!r} not found in {DATASET}")


def fetch(url):
    """Download the CSV and return cleaned row dicts.

    Deliberately not a generator: the download has to happen when this is
    called, so a failure is raised here where it can be retried, rather than
    halfway through the caller's insert loop.
    """
    r = get(url, headers={"User-Agent": "monsoon-to-plate"})
    return parse(r.text)


def parse(text):
    """Parse WFP CSV text into row dicts, skipping the HXL tag row."""
    for row in csv.DictReader(io.StringIO(text)):
        date = (row.get("date") or "").strip()
        if date[:2] not in _CENTURIES:
            continue
        price = _num(row.get("price"))
        if price is None:
            continue
        yield {
            "date": date,
            "admin1": (row.get("admin1") or "").strip(),
            "admin2": (row.get("admin2") or "").strip(),
            "market": (row.get("market") or "").strip(),
            "market_id": (row.get("market_id") or "").strip(),
            "latitude": _num(row.get("latitude")),
            "longitude": _num(row.get("longitude")),
            "category": (row.get("category") or "").strip(),
            "commodity": (row.get("commodity") or "").strip(),
            "unit": (row.get("unit") or "").strip(),
            "pricetype": (row.get("pricetype") or "").strip(),
            "currency": (row.get("currency") or "").strip(),
            "price": price,
            "usdprice": _num(row.get("usdprice")),
        }


def _num(v):
    """WFP prices arrive clean, but tolerate commas, currency marks and blanks."""
    if v is None:
        return None
    s = str(v).strip().replace(",", "").replace("₹", "")
    if s in ("", "NA", "NR", "-"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


COLUMNS = ("date", "admin1", "admin2", "market", "market_id", "latitude",
           "longitude", "category", "commodity", "unit", "pricetype",
           "currency", "price", "usdprice")


def load(conn, rows):
    """Upsert rows into the prices table. Returns the number written."""
    sql = (f"INSERT OR REPLACE INTO prices ({','.join(COLUMNS)}) "
           f"VALUES ({','.join('?' * len(COLUMNS))})")
    n = 0
    batch = []
    for row in rows:
        batch.append(tuple(row[c] for c in COLUMNS))
        if len(batch) >= 5000:
            conn.executemany(sql, batch)
            n += len(batch)
            batch = []
    if batch:
        conn.executemany(sql, batch)
        n += len(batch)
    conn.commit()
    return n


def main():
    sys.path.insert(0, str(__import__("pathlib").Path(__file__).parent.parent))
    import db

    url, modified = resolve()
    conn = db.connect()
    if db.get_meta(conn, "wfp_last_modified") == modified:
        print(f"no new WFP release (still {modified}) - skipping download")
        return 0
    print(f"fetching {url}")
    n = load(conn, fetch(url))
    db.set_meta(conn, "wfp_last_modified", modified)
    conn.commit()
    print(f"loaded {n:,} price rows (WFP release {modified})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
