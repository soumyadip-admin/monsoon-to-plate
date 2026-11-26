"""Work out how long it takes rain to show up in a food price.

For each market and commodity we correlate monthly rainfall at the market's
own coordinate against the price N months later, for N in 0..8, and keep the
lag with the strongest relationship.

Caveat worth repeating in the UI: these are correlations on monthly data over
decades, and nominal prices drift upward with inflation. Prices are
de-trended before correlating, which removes most of that drift, but this
still does not demonstrate causation.
"""
import json
import math
import sys
from statistics import mean

MAX_LAG = 8
MIN_MONTHS = 24          # below this the correlation is not worth reporting

# Nine lags are tested per pair, so some strong-looking r values are luck.
# A rough 95% threshold for Pearson r is 2/sqrt(n); anything near that on a
# short series should not be presented as a finding.
def confidence(r, n):
    """'strong' | 'weak' | 'noise' - what the UI should be willing to claim."""
    if r is None or n < MIN_MONTHS:
        return "noise"
    threshold = 2 / (n ** 0.5)
    if abs(r) < threshold:
        return "noise"
    return "strong" if n >= 60 and abs(r) >= threshold * 1.5 else "weak"


# Tier weight, scaled past anything the rest of `rank` can reach. At a natural
# 0/1/2 the gap between tiers is 1.0, which is exactly the range of |r|, so the
# edge penalty below was enough on its own to drop a strong curve under a
# flattering weak one.
_TIER = {"strong": 20, "weak": 10}
EDGE_PENALTY = 0.5


def rank(confidence_, best_r, best_lag, max_lag=MAX_LAG):
    """How much weight a curve can carry. Higher is better; the page opens on
    the highest, and the share card quotes it.

    Evidence first: a weak r = 0.62 on 32 months is a worse thing to lead with
    than a strong r = 0.42 on 118, so the tier dominates and |r| only breaks
    ties inside a tier.

    A peak sitting on lag 0 or lag max_lag is docked, because those are the
    ends of the search window and a maximum at the edge of a range is not
    demonstrably a maximum: the real one may lie outside and the engine simply
    clipped to the boundary. Left unpenalised, the page opened on Port Blair
    onions, lag 8, r = -0.43 - an island group 1,300 km offshore that ships
    its onions in.

    web/js/app.js carries a copy of this, because the page ranks client-side
    from data it already has rather than making another request. A test
    asserts the two agree.
    """
    edge = EDGE_PENALTY if best_lag in (0, max_lag) else 0.0
    return _TIER.get(confidence_, 0) + abs(best_r or 0.0) - edge


def sign_test(positive, total):
    """Two-sided p for a split this lopsided if each direction were a coin flip.

    Scoring one curve says whether that market's prices move with its rain.
    Nearly every market moving the *same* way says something the individual r
    values cannot, and this is the arithmetic for how surprised to be. No
    count is quoted here on purpose: the backfill moves it every night, and a
    docstring that goes stale is worse than one that does not try.

    The sign is the right thing to test. `curve` picks the lag with the
    largest |r|, which inflates the magnitude of every r it reports - nine
    tries at a maximum - but it does not prefer a positive one to a negative
    one. So under the null the sign really is a coin flip, even though the
    size is not.

    What this does not buy is independence. Neighbouring markets share
    weather, and onions move between them by road, so N markets are not N
    experiments. Read a very small p as "this is not an artefact of how the
    lag was chosen", not as a significance claim.
    """
    if total <= 0:
        return 1.0
    lopsided = max(positive, total - positive)
    tail = sum(math.comb(total, i) for i in range(lopsided, total + 1))
    return min(1.0, 2 * tail / 2 ** total)


def pearson(xs, ys):
    """Plain Pearson r. Returns None when the sample is degenerate."""
    n = len(xs)
    if n < 3:
        return None
    mx, my = mean(xs), mean(ys)
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    den = (sum((x - mx) ** 2 for x in xs) * sum((y - my) ** 2 for y in ys)) ** 0.5
    return num / den if den else None


def detrend(values, times=None):
    """Remove the linear time trend, so inflation does not fake a correlation.

    The fit runs against elapsed months where they are known, not array
    position. With gaps in the series those are two different lines, and the
    thing being removed is a trend in time.
    """
    n = len(values)
    if n < 3:
        return values
    xs = list(times) if times is not None else list(range(n))
    mx, my = mean(xs), mean(values)
    den = sum((x - mx) ** 2 for x in xs)
    if not den:
        return values
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, values)) / den
    return [y - (my + slope * (x - mx)) for x, y in zip(xs, values)]


def dominant_series(conn, market, commodity):
    """Pick one (pricetype, unit) pair for a market/commodity.

    Several markets report the same commodity as both Retail ₹/KG and
    Wholesale ₹/100KG. Averaging across them produces a number that is not a
    price of anything: Chennai rice came out at 834, blending 23 ₹/KG retail
    with 1,983 ₹/100KG wholesale. Retail in the smallest unit is preferred,
    and ties break on how much history the combination has.
    """
    rows = conn.execute("""
        SELECT pricetype, unit, COUNT(*) AS n
        FROM prices
        WHERE market = ? AND commodity = ? AND price IS NOT NULL
        GROUP BY pricetype, unit
    """, (market, commodity)).fetchall()
    if not rows:
        return None, None
    best = max(rows, key=lambda r: (r["pricetype"] == "Retail",
                                    r["unit"] == "KG",
                                    r["n"]))
    return best["pricetype"], best["unit"]


def series_for(conn, market, commodity, pricetype=None, unit=None):
    """Monthly price and rainfall for one market/commodity, aligned on month.

    Restricted to a single pricetype and unit so the average is meaningful.
    """
    if pricetype is None or unit is None:
        pricetype, unit = dominant_series(conn, market, commodity)
    if pricetype is None:
        return [], [], []
    rows = conn.execute("""
        SELECT substr(p.date, 1, 7) AS month,
               AVG(p.price)         AS price,
               w.rain_mm            AS rain
        FROM prices p
        JOIN weather w
          ON w.latitude  = ROUND(p.latitude, 2)
         AND w.longitude = ROUND(p.longitude, 2)
         AND w.month     = substr(p.date, 1, 7)
        WHERE p.market = ? AND p.commodity = ? AND p.price IS NOT NULL
          AND p.pricetype = ? AND p.unit = ?
        GROUP BY month
        ORDER BY month
    """, (market, commodity, pricetype, unit)).fetchall()
    return ([r["month"] for r in rows],
            [r["price"] for r in rows],
            [r["rain"] for r in rows])


def month_index(month):
    """'2024-03' -> a monotonic integer, so lags are calendar months."""
    year, mon = month.split("-")
    return int(year) * 12 + int(mon)


def curve(months, prices, rains, max_lag=MAX_LAG):
    """Correlation between rain in a month and the price N calendar months on.

    The offset is in real months, not array positions. 88 of 118 joined
    series have gaps in them, so stepping forward by index silently compares
    the wrong pair of months: one Thiruvananthapuram tomato result moved from
    lag 1 at r=+0.42 to lag 7 at r=-0.42 once this was corrected.
    """
    index = [month_index(m) for m in months]
    flat = detrend(prices, index)
    by_month = {month_index(m): v for m, v in zip(months, flat)}
    rain_by_month = {month_index(m): r for m, r in zip(months, rains)}
    out = []
    for lag in range(max_lag + 1):
        xs, ys = [], []
        for m, rain in rain_by_month.items():
            price = by_month.get(m + lag)
            if rain is not None and price is not None:
                xs.append(rain)
                ys.append(price)
        r = pearson(xs, ys) if len(xs) >= MIN_MONTHS else None
        out.append({"lag": lag, "r": round(r, 4) if r is not None else None,
                    "n": len(xs)})
    return out


def pairs(conn, min_months=MIN_MONTHS):
    """Market/commodity pairs with enough joined history to analyse."""
    return conn.execute("""
        SELECT p.market, p.commodity, p.admin1,
               ROUND(p.latitude, 2)  AS lat,
               ROUND(p.longitude, 2) AS lon,
               COUNT(DISTINCT substr(p.date, 1, 7)) AS n
        FROM prices p
        JOIN weather w
          ON w.latitude  = ROUND(p.latitude, 2)
         AND w.longitude = ROUND(p.longitude, 2)
         AND w.month     = substr(p.date, 1, 7)
        GROUP BY p.market, p.commodity
        HAVING n >= ?
        ORDER BY n DESC
    """, (min_months,)).fetchall()


def build(conn, verbose=True):
    """Compute and store the lag curve for every eligible pair."""
    conn.execute("DELETE FROM lags")      # pairs can disappear between runs
    found = pairs(conn)
    if verbose:
        print(f"{len(found)} market/commodity pairs with >= {MIN_MONTHS} joined months")
    written = 0
    for p in found:
        pricetype, unit = dominant_series(conn, p["market"], p["commodity"])
        months, prices, rains = series_for(conn, p["market"], p["commodity"],
                                           pricetype, unit)
        c = curve(months, prices, rains)
        scored = [x for x in c if x["r"] is not None]
        if not scored:
            continue
        best = max(scored, key=lambda x: abs(x["r"]))
        for point in c:
            point["confidence"] = confidence(point["r"], point["n"])
        conn.execute(
            "INSERT OR REPLACE INTO lags VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (p["market"], p["commodity"], p["admin1"], p["lat"], p["lon"],
             best["lag"], best["r"], best["n"], json.dumps(c),
             confidence(best["r"], best["n"]), pricetype, unit),
        )
        written += 1
    conn.commit()
    if verbose:
        print(f"stored {written} lag curves")
    return written


def main():
    sys.path.insert(0, str(__import__("pathlib").Path(__file__).parent.parent))
    import db
    build(db.connect())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
