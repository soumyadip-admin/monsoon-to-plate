"""Pull rainfall and temperature history for each market coordinate.

Open-Meteo's archive serves ERA5 reanalysis back to 1940 with no API key.
One request covers a market's entire history, so a full backfill of ~168
Indian market coordinates costs ~168 calls against a 10,000/day limit.

Rate limits are per IP and shared by every visitor on a Render instance, so
this runs as a scheduled job and writes to SQLite. Nothing here should ever
be called from a web request.

Data licence: CC BY 4.0. Show "Weather data by Open-Meteo.com" in the UI.
The free tier is non-commercial: no ads, no paid plans on top of it.
"""
import calendar
import sys
import time
from collections import defaultdict

import requests

ARCHIVE = "https://archive-api.open-meteo.com/v1/archive"
START = "1965-01-01"
TIMEOUT = 180
PAUSE = 2.0           # measured: the limiter is far tighter than 600/min implies

# Open-Meteo does not charge one call per request. Anything over 14 days or 10
# variables is weighted, so a 62-year three-variable pull costs roughly
#   (22,604 days / 14) * (3 variables / 10) ~= 480 calls
# against a 5,000/hour and 10,000/day budget. Measured in practice: six
# coordinates went through before the limiter started returning 429.
#
# Consequences, all handled below:
#   - the full backfill is a multi-night job, not a single run
#   - DAILY_VARS is deliberately short; every extra variable multiplies cost
#   - a 429 is a hard stop for the run, not something to hammer through
DAILY_VARS = "precipitation_sum,temperature_2m_max,temperature_2m_min"
CHEAP_VARS = "precipitation_sum"       # ~3x cheaper when you only need rain


class RateLimited(Exception):
    """Open-Meteo refused the request. Stop the run and resume next schedule."""


def monthly(lat, lon, start=START, end=None, variables=DAILY_VARS, retries=2):
    """Return {YYYY-MM: (rain_mm, tmax_c, tmin_c)} for one coordinate."""
    end = end or time.strftime("%Y-%m-%d", time.gmtime(time.time() - 7 * 86400))
    params = {
        "latitude": lat,
        "longitude": lon,
        "start_date": start,
        "end_date": end,
        "daily": variables,
        "timezone": "Asia/Kolkata",
    }
    for attempt in range(retries + 1):
        r = requests.get(ARCHIVE, timeout=TIMEOUT, params=params)
        if r.status_code == 429:
            wait = int(r.headers.get("Retry-After", 0))
            if attempt < retries and wait and wait <= 120:
                time.sleep(wait)
                continue
            raise RateLimited(f"429 after {attempt + 1} attempt(s)")
        r.raise_for_status()
        return aggregate(r.json()["daily"])
    raise RateLimited("exhausted retries")


def aggregate(daily):
    """Roll daily ERA5 values up to monthly totals and means."""
    rain = defaultdict(float)
    wet_days = defaultdict(int)
    tmax = defaultdict(list)
    tmin = defaultdict(list)
    days = defaultdict(int)
    for t, p, hi, lo in zip(daily["time"], daily["precipitation_sum"],
                            daily["temperature_2m_max"], daily["temperature_2m_min"]):
        m = t[:7]
        days[m] += 1
        if p is not None:
            rain[m] += p
            wet_days[m] += 1
        if hi is not None:
            tmax[m].append(hi)
        if lo is not None:
            tmin[m].append(lo)
    out = {}
    for m in sorted(days):
        # A month missing days would look unusually dry, and ERA5 runs about
        # five days behind, so the newest month is always short. Drop it.
        year, mon = (int(v) for v in m.split("-"))
        in_month = calendar.monthrange(year, mon)[1]
        if days[m] < in_month:
            continue
        # A total needs every reading; a mean does not. A month with no
        # precipitation at all was being stored as 0 mm, which reads as a
        # bone-dry month and goes straight into the correlation.
        total = round(rain[m], 1) if wet_days[m] == in_month else None
        out[m] = (
            total,
            round(sum(tmax[m]) / len(tmax[m]), 2) if tmax.get(m) else None,
            round(sum(tmin[m]) / len(tmin[m]), 2) if tmin.get(m) else None,
        )
    return out


def coordinates(conn):
    """Market coordinates that carry price data, best ones first.

    The order matters more than it looks. The limiter allows roughly twenty
    coordinates a day against a queue of 168, so this ordering decides what
    the site contains for the next month - not merely what it contains
    eventually.

    Sorted by latitude, which is what this did first, the backfill walks up
    the map from the southern tip and a month of work buys you Kerala and
    Tamil Nadu. So instead: take the longest price history from each state in
    turn, round-robin. The queue fills out across India rather than across one
    corner of it, and every coordinate fetched is the best one left in its
    state.
    """
    rows = conn.execute("""
        SELECT ROUND(latitude, 2)  AS lat,
               ROUND(longitude, 2) AS lon,
               COALESCE(admin1, '') AS state,
               COUNT(DISTINCT substr(date, 1, 7)) AS months,
               COUNT(DISTINCT commodity)          AS commodities
        FROM prices
        WHERE latitude IS NOT NULL AND longitude IS NOT NULL
        GROUP BY lat, lon, state
        ORDER BY months DESC, commodities DESC, lat, lon
    """).fetchall()

    by_state = defaultdict(list)
    for r in rows:
        by_state[r["state"]].append(dict(r))
    # States in order of their best market, so the first few fetches are the
    # strongest the country has rather than whichever state sorts first.
    order = sorted(by_state.values(), key=lambda v: -v[0]["months"])

    out = []
    for i in range(max(len(v) for v in order) if order else 0):
        for state_rows in order:
            if i < len(state_rows):
                out.append(state_rows[i])
    return out


def pending(conn):
    """Coordinates that still need fetching. The backfill resumes from here."""
    done = {(r["latitude"], r["longitude"])
            for r in conn.execute("SELECT DISTINCT latitude, longitude FROM weather")}
    return [c for c in coordinates(conn) if (c["lat"], c["lon"]) not in done]


def backfill(conn, limit=None, verbose=True, **kw):
    """Fetch weather for market coordinates not already cached.

    Resumable by design: each run writes what it gets and stops cleanly on a
    429, so the scheduled job chips away at the backlog night after night.
    """
    todo = pending(conn)
    total = len(coordinates(conn))
    if limit:
        todo = todo[:limit]
    if verbose:
        print(f"{total} coordinates, {total - len(pending(conn))} cached, "
              f"{len(todo)} queued this run")

    written = 0
    for i, c in enumerate(todo, 1):
        try:
            series = monthly(c["lat"], c["lon"], **kw)
        except RateLimited as exc:
            print(f"  [{i}/{len(todo)}] rate limited ({exc}) - stopping, "
                  f"{len(todo) - i + 1} left for the next run")
            break
        except requests.RequestException as exc:
            print(f"  [{i}/{len(todo)}] {c['lat']},{c['lon']} FAILED: {exc}")
            continue
        conn.executemany(
            "INSERT OR REPLACE INTO weather VALUES (?,?,?,?,?,?)",
            [(c["lat"], c["lon"], m, v[0], v[1], v[2]) for m, v in series.items()],
        )
        conn.commit()
        written += len(series)
        if verbose:
            print(f"  [{i}/{len(todo)}] {c['lat']},{c['lon']} -> {len(series)} months")
        time.sleep(PAUSE)
    return written


def main():
    sys.path.insert(0, str(__import__("pathlib").Path(__file__).parent.parent))
    import db

    conn = db.connect()
    limit = int(sys.argv[1]) if len(sys.argv) > 1 else 20
    n = backfill(conn, limit=limit)
    left = len(pending(conn))
    print(f"wrote {n:,} market-months; {left} coordinates still pending")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
