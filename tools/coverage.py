"""Rewrite the counts in README.md from the database.

The coverage figures are the project's pitch - how many coordinates, how many
curves, which onion markets clear the bar - and the nightly job moves every
one of them. Hand-maintained, they would be wrong by the second night and
stay wrong, which is a worse look than a smaller honest number.

So the job updates them. Each block below lives between a pair of HTML
comments in the README; everything outside those markers is prose and is
never touched.

    python tools/coverage.py            rewrite README.md in place
    python tools/coverage.py --check    exit 1 if it is out of date

--check is for a human before a hand commit. It is deliberately *not* in the
test suite: the nightly job changes the database and then runs the tests as a
gate, so a check against the live database would fail every single night, on
the one path that is supposed to be unattended.
"""
import sys
import textwrap
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

import db                                    # noqa: E402
from analysis import lag                     # noqa: E402
from ingest import weather                   # noqa: E402

README = ROOT / "README.md"
SEED = ROOT / "data" / "weather-seed.csv.gz"


def _one(conn, sql, default=0):
    """First column of the first row, or `default` if there is no row.

    An empty table is a normal state here - a half-built database on a first
    deploy - and it must not crash the tool that writes the README.
    """
    row = conn.execute(sql).fetchone()
    return default if row is None or row[0] is None else row[0]


def facts(conn):
    """Everything the generated blocks need, read once."""
    f = {
        "prices": _one(conn, "SELECT COUNT(*) FROM prices"),
        "first": _one(conn, "SELECT MIN(date) FROM prices", ""),
        "last": _one(conn, "SELECT MAX(date) FROM prices", ""),
        "price_markets": _one(conn, "SELECT COUNT(*) FROM "
                                    "(SELECT DISTINCT market, admin1 FROM prices)"),
        "states": _one(conn, "SELECT COUNT(DISTINCT admin1) FROM prices"),
        "commodities": _one(conn, "SELECT COUNT(DISTINCT commodity) FROM prices"),
        "coords": _one(conn, "SELECT COUNT(*) FROM "
                             "(SELECT DISTINCT latitude, longitude FROM weather)"),
        "months_each": _one(conn, "SELECT COUNT(*) FROM weather GROUP BY "
                                  "latitude, longitude ORDER BY 1 DESC LIMIT 1"),
        "weather_rows": _one(conn, "SELECT COUNT(*) FROM weather"),
        "curves": _one(conn, "SELECT COUNT(*) FROM lags"),
        "lag_markets": _one(conn, "SELECT COUNT(*) FROM "
                                  "(SELECT DISTINCT market, admin1 FROM lags)"),
        "queue": len(weather.coordinates(conn)),
        "seed_kb": round(SEED.stat().st_size / 1000) if SEED.exists() else 0,
    }
    f["weather_from"] = _one(conn, "SELECT MIN(month) FROM weather", "")
    tiers = dict(conn.execute("SELECT confidence, COUNT(*) FROM lags GROUP BY 1"))
    f.update(noise=tiers.get("noise", 0), weak=tiers.get("weak", 0),
             strong=tiers.get("strong", 0))
    return f


def onions(conn):
    """Every onion curve, which is the closest thing here to a finding."""
    return conn.execute("""
        SELECT market, best_lag, best_r, n_months, confidence
        FROM lags
        WHERE LOWER(commodity) LIKE '%onion%'
        ORDER BY best_r DESC, n_months DESC
    """).fetchall()


# Below this a sign test says nothing: eight markets all agreeing is a p of
# 0.008 and happens by chance somewhere in a list this long.
MIN_MARKETS = 10


def directions(conn):
    """Per commodity: how many markets, how many moved the same way, and how
    surprising that is. Sorted by surprise."""
    rows = conn.execute("""
        SELECT commodity,
               COUNT(*) AS n,
               SUM(CASE WHEN best_r > 0 THEN 1 ELSE 0 END) AS up
        FROM lags
        GROUP BY commodity
        HAVING n >= ?
    """, (MIN_MARKETS,)).fetchall()
    out = [(r["commodity"], r["n"], r["up"], lag.sign_test(r["up"], r["n"]))
           for r in rows]
    return sorted(out, key=lambda t: t[3])


def wrap(text, width=96):
    """Hard-wrap a paragraph, so a regenerated line reads like the hand ones."""
    return "\n".join(textwrap.wrap(text, width))


def signed(r):
    """+0.419 / −0.432, with the minus sign the rest of the README uses."""
    return f"{r:+.3f}".replace("-", "−")


def blocks(conn):
    f = facts(conn)
    ymd = lambda d: d[:7] if d else "?"                              # noqa: E731

    status = (
        f"| Price rows | **{f['prices']:,}** ({ymd(f['first'])} → "
        f"{ymd(f['last'])}, retail, {f['price_markets']} markets, "
        f"{f['states']} states, {f['commodities']} commodities) |\n"
        f"| Weather | {f['months_each']} complete months per coordinate, "
        f"ERA5 via Open-Meteo, from {f['weather_from'][:4]} |\n"
        f"| Coordinates cached | {f['coords']} of {f['queue']} — the rest "
        f"is a rate-limited backfill, see below |\n"
        f"| Lag curves | {f['curves']} over {f['lag_markets']} markets, one per "
        f"market/commodity pair with ≥ 24 joined months |"
    )

    seed = (f"| Weather | `data/weather-seed.csv.gz`, committed — "
            f"{f['weather_rows']:,} month-rows, {f['seed_kb']} KB | instant |")

    shipped = str(f["coords"])

    tiers = wrap(f"Over the {f['coords']} coordinates cached so far, "
                 f"{f['noise']} pairs scored `noise`, {f['weak']} `weak` and "
                 f"{f['strong']} `strong`.")

    rows = onions(conn)
    up = [r for r in rows if r["best_r"] > 0]
    strong_up = [r for r in up if r["confidence"] == "strong"]
    down = [r for r in rows if r["best_r"] <= 0 and r["confidence"] == "strong"]

    lead = (f"The closest thing here to a real finding is onions. {len(rows)} "
            f"market{'s' if len(rows) != 1 else ''} "
            f"ha{'ve' if len(rows) != 1 else 's'} an onion curve and "
            f"{len(up)} of them are **positive**.")

    if strong_up:
        # Early in a backfill there may be none of these, and a job that dies
        # here dies after it has already spent the day's rate limit.
        lags = sorted({r["best_lag"] for r in strong_up})
        span = f"lag {lags[0]}" if len(lags) == 1 else f"lag {lags[0]}–{lags[-1]}"
        table = ["| Market | Lag | r | Joined months |", "|---|---|---|---|"]
        table += [f"| {r['market']} | {r['best_lag']} | {signed(r['best_r'])} | "
                  f"{r['n_months']} |" for r in strong_up]
        onion = wrap(f"{lead} {len(strong_up)} of those clear the `strong` bar, "
                     f"on separate price series, peaking at {span}:")
        onion += "\n\n" + "\n".join(table)
    else:
        onion = wrap(f"{lead} None clear the `strong` bar yet - that wants "
                     f"more coordinates, which is what the backfill is for.")

    if down:
        many = len(down) > 1
        named = ", ".join(f"**{r['market']}** (lag {r['best_lag']}, "
                          f"r = {signed(r['best_r'])})" for r in down)
        note = ""
        if all(r["best_lag"] in (0, lag.MAX_LAG) for r in down):
            subject = ("It sits" if len(down) == 1 else
                       "Both sit" if len(down) == 2 else "They all sit")
            note = (f" {subject} at the edge of "
                    f"the {lag.MAX_LAG}-month search window, which is the "
                    f"shape of a fit with nothing underneath it: the engine "
                    f"had nowhere further to look and stopped there.")
        onion += "\n\n" + wrap(
            f"{len(down)} strong onion curve{'s' if many else ''} "
            f"run{'' if many else 's'} the other way: {named}." + note)

    # Which market the page opens on is decided by lag.rank, so the backfill
    # moves it the night a stronger curve lands.
    scored = [r for r in conn.execute(
        "SELECT market, commodity, best_lag, best_r, n_months, confidence "
        "FROM lags WHERE confidence != 'noise'")]
    if scored:
        t = max(scored, key=lambda r: lag.rank(r["confidence"], r["best_r"],
                                               r["best_lag"]))
        opens = wrap(f"It opens on **{t['market']} {t['commodity'].lower()}, "
                     f"lag {t['best_lag']}, r = {signed(t['best_r'])} over "
                     f"{t['n_months']} months**, and which market that is gets "
                     f"picked rather than hardcoded.")
    else:
        opens = "It opens on the strongest curve the database holds."

    dirs = directions(conn)
    if dirs:
        cutoff = 0.05 / len(dirs)          # Bonferroni, because 21 tries is 21 tries
        survivors = [d for d in dirs if d[3] < cutoff]
        head = wrap(
            f"Twenty-one commodities is twenty-one chances to find something, so "
            f"the bar moves with the number of tries: {len(dirs)} commodities have "
            f"curves in at least {MIN_MARKETS} markets, which puts a Bonferroni "
            f"threshold at 0.05 / {len(dirs)} = {cutoff:.1e}.")
        table = ["| Commodity | Markets | Same direction | p | |",
                 "|---|---:|---:|---:|---|"]
        for name, n, up, p in dirs:
            agree = max(up, n - up)
            way = "up" if up >= n - up else "down"
            verdict = "**survives**" if p < cutoff else ""
            table.append(f"| {name} | {n} | {agree} {way} | {p:.1e} | {verdict} |")
        if survivors:
            named = ", ".join(f"**{s[0]}** (p = {s[3]:.0e})" for s in survivors)
            tail = wrap(
                f"One clears it: {named}. Everything else in the list is the "
                f"coin landing where coins land. That is the honest shape of "
                f"this result — not twenty findings, one.")
        else:
            tail = wrap("Nothing clears it yet. With the backfill still "
                        "running that is the expected answer, and saying so is "
                        "the point of the table.")
        signs = head + "\n\n" + "\n".join(table) + "\n\n" + tail
    else:
        signs = wrap("Not enough markets yet to test whether any commodity "
                     "moves consistently. The backfill is what fixes that.")

    # `shipped` is a bare number inside a sentence, so it gets no surrounding
    # newlines; the rest are whole blocks and need them.
    return {"status": f"\n{status}\n", "seed": f"\n{seed}\n",
            "shipped": shipped, "tiers": f"\n{tiers}\n",
            "onions": f"\n{onion}\n", "opens": f"\n{opens}\n",
            "signs": f"\n{signs}\n"}


def render(text, conn):
    out = text
    for name, body in blocks(conn).items():
        start, end = f"<!-- {name}:start -->", f"<!-- {name}:end -->"
        if start not in out or end not in out:
            raise LookupError(f"README.md has no {start} ... {end} markers")
        head, rest = out.split(start, 1)
        _, tail = rest.split(end, 1)
        out = f"{head}{start}{body}{end}{tail}"
    return out


def main():
    conn = db.connect()
    current = README.read_text(encoding="utf-8")
    updated = render(current, conn)
    if "--check" in sys.argv:
        if current != updated:
            print("README.md is out of date - run: python tools/coverage.py",
                  file=sys.stderr)
            return 1
        print("README.md matches the database")
        return 0
    if current == updated:
        print("README.md already matches the database")
        return 0
    README.write_text(updated, encoding="utf-8")
    print("rewrote README.md from the database")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
