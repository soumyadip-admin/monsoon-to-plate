"""Monsoon to Plate - read-only API over the precomputed SQLite database.

Every route reads from local tables. Nothing here calls Open-Meteo or HDX at
request time: those limits are per IP and shared by all visitors, so live
calls would take the whole site down under load. Refresh happens in the
scheduled job, not here.
"""
import json
import os
import sqlite3
from html import escape
from pathlib import Path

from flask import Flask, Response, g, jsonify, request

import db
from analysis import lag as lagmod

app = Flask(__name__, static_folder="web", static_url_path="/static")

ATTRIBUTION = {
    "prices": "Food prices: WFP via HDX (CC BY-IGO), sourced from the "
              "Department of Consumer Affairs, Government of India via FAO GIEWS",
    "weather": "Weather data by Open-Meteo.com (CC BY 4.0), ERA5 reanalysis",
}

MAX_LIMIT = 2000


class BadRequest(Exception):
    """A query string the caller got wrong, answered with 400 instead of 500."""


@app.errorhandler(BadRequest)
def _bad_request(err):
    return jsonify({"error": str(err)}), 400


@app.errorhandler(sqlite3.OperationalError)
def _no_database(err):
    # Free Render instances have no disk, so a missing or half-copied database
    # is the likeliest production failure. Say so instead of throwing a 500.
    return jsonify({"error": "database not available", "detail": str(err),
                    "hint": f"expected at {db.DB_PATH}"}), 503


# Everything the page loads comes from this origin: three ES modules, one
# stylesheet, one PNG, and a favicon that is an inline SVG data URI. So the
# policy can be as tight as it reads. `data:` is there for that favicon alone.
# No inline script and no inline style, which is why the noscript box carries
# a class rather than a style attribute.
# frame-ancestors allows github.io so the live site can be embedded in a
# GitHub Pages portfolio, which is a thing someone will reasonably want to do
# with it. Framing is only dangerous where a click can change something, and
# nothing here is authenticated and no route writes - the whole API is GET
# over a read-only database. Everything else stays shut.
CSP = ("default-src 'self'; img-src 'self' data:; style-src 'self'; "
       "script-src 'self'; connect-src 'self'; font-src 'self'; "
       "object-src 'none'; base-uri 'none'; form-action 'none'; "
       "frame-ancestors 'self' https://*.github.io")


@app.after_request
def _headers(resp):
    # The front end is served from a different origin while developing, and
    # these routes are public read-only data anyway.
    resp.headers["Access-Control-Allow-Origin"] = "*"
    # Only cache successful data. A cached 400 would outlive the typo that
    # caused it, and Render polls /health expecting a live answer.
    if resp.status_code == 200 and request.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "public, max-age=3600"
    else:
        resp.headers["Cache-Control"] = "no-store"
    # Nothing here is authenticated and nothing here writes, so these are not
    # load-bearing. They are set because a site with a public URL gets scanned,
    # and the cost of being correct about it is four lines.
    resp.headers["Content-Security-Policy"] = CSP
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    resp.headers["Permissions-Policy"] = ("geolocation=(), microphone=(), "
                                          "camera=(), interest-cohort=()")
    return resp


@app.errorhandler(404)
def _not_found(_err):
    """A wrong URL should look like the rest of the site, not like 1996.

    Flask's default is unstyled Times New Roman, and the likeliest way anyone
    sees it is a stale link from somewhere else - which is exactly the moment
    to look deliberate and offer the way back.
    """
    if request.path.startswith("/api/"):
        return jsonify({"error": "no such route", "path": request.path,
                        "routes": ["/api/markets", "/api/series/<market>/<commodity>",
                                   "/api/lag/<commodity>", "/api/prices",
                                   "/api/commodities", "/api/states",
                                   "/api/findings", "/api/weather",
                                   "/health"]}), 404
    return Response(_page("404", "No such page",
                          "That address does not exist here. The map of "
                          "rainfall and prices is on the front page."),
                    status=404, mimetype="text/html")


@app.errorhandler(500)
def _server_error(_err):
    return Response(_page("500", "Something broke",
                          "That is on us, not on you. The front page should "
                          "still work."),
                    status=500, mimetype="text/html")


def _page(code, title, body):
    """A minimal page in the site's own colours, with no JavaScript at all."""
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(code)} — Monsoon to Plate</title>
<link rel="stylesheet" href="/static/css/app.css">
<link rel="icon" href="data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'><text y='26' font-size='26'>🌧️</text></svg>">
</head>
<body class="plain">
<main class="shell">
  <p class="eyebrow">{escape(code)}</p>
  <h1>{escape(title)}</h1>
  <p class="lede">{escape(body)}</p>
  <p><a class="chip" href="/">Back to the front page</a>
     <a class="chip" href="/api/markets">The data</a></p>
</main>
</body>
</html>
"""


def _conn():
    """One connection per request, closed on teardown.

    Opening one per call and leaving it to the garbage collector left 18
    simultaneous handles open on a 55 MB file after a few hundred requests.
    """
    if "conn" not in g:
        g.conn = db.connect(setup=False)
    return g.conn


@app.teardown_appcontext
def _close(_exc):
    conn = g.pop("conn", None)
    if conn is not None:
        conn.close()


def _int_arg(name, default, low, high):
    """Parse an integer query arg, or 400. Unparsed, this was a 500 and a DoS:
    ?limit=-1 became `LIMIT -1`, which SQLite reads as unlimited and returned
    all 216,151 price rows in one 28 MB response."""
    raw = request.args.get(name)
    if raw is None or raw == "":
        return default
    try:
        val = int(raw)
    except ValueError:
        raise BadRequest(f"{name} must be a whole number, got {raw!r}")
    return max(low, min(val, high))


def _float_arg(name):
    raw = request.args.get(name)
    if raw is None or raw == "":
        return None
    try:
        return float(raw)
    except ValueError:
        raise BadRequest(f"{name} must be a number, got {raw!r}")


def site_root():
    """The public base URL of this site, with the scheme the visitor used.

    `request.url_root` alone is not enough behind Render. Render terminates
    TLS at its proxy and talks to the container over plain HTTP, so the scheme
    has to come from the X-Forwarded-Proto header - and gunicorn only honours
    that header from an address in `forwarded_allow_ips`, which defaults to
    127.0.0.1. Render's proxy is not on 127.0.0.1, so the header is dropped
    and an https page would advertise an http card.

    RENDER_EXTERNAL_URL is set by the platform rather than sent by a client,
    so it needs no trust decision. Preferring it only when the request did not
    already arrive over https keeps a custom domain working, and leaves local
    development on http://127.0.0.1 alone.
    """
    root = request.url_root.rstrip("/")
    if not root.startswith("https://"):
        root = os.environ.get("RENDER_EXTERNAL_URL", "").rstrip("/") or root
    return root


def headline_curve(conn):
    """The curve the page will open on, by the ranking in analysis/lag.py.

    The share card quotes it. Computed here rather than written into the HTML
    because the backfill adds markets nightly and the top curve moves: on the
    day the card said "Ernakulam onions" the page had already moved on to
    Kolkata tomatoes, and a card that argues with the page it links to is
    worse than no card.
    """
    rows = conn.execute("""
        SELECT market, commodity, best_lag, best_r, n_months, confidence
        FROM lags WHERE confidence != 'noise'
    """).fetchall()
    if not rows:
        return None
    return max(rows, key=lambda r: lagmod.rank(r["confidence"], r["best_r"],
                                               r["best_lag"]))


def is_plural(commodity):
    """Does this commodity name take a plural verb?

    "Onions cost more", but "wheat costs more". The head noun is whatever comes
    before the bracket, so "Lentils (moong)" is plural and "Milk (pasteurized)"
    is not. web/js/app.js carries the same rule for the page's own headline,
    and a test pins the two together.
    """
    return commodity.split("(")[0].strip().lower().endswith("s")


def card_text(conn):
    """(title, description) for the link preview, or None to keep the file's."""
    top = headline_curve(conn)
    if top is None:
        return None
    direction = ("rise" if top["best_r"] > 0 else "fall") \
        + ("" if is_plural(top["commodity"]) else "s")
    months = ("in the same month"
              if top["best_lag"] == 0 else
              f"{top['best_lag']} month{'' if top['best_lag'] == 1 else 's'} later")
    n_markets = conn.execute("SELECT COUNT(*) FROM "
                             "(SELECT DISTINCT market, admin1 FROM lags)"
                             ).fetchone()[0]
    n_prices = conn.execute("SELECT COUNT(*) FROM prices").fetchone()[0]
    title = (f"Monsoon to Plate — {top['market']}'s "
             f"{top['commodity'].lower()} {direction} {months}")
    desc = (f"62 years of ERA5 rainfall joined to {n_prices:,} Indian food "
            f"prices across {n_markets} market{'' if n_markets == 1 else 's'}. "
            f"The strongest curve in the set: {top['market']} "
            f"{top['commodity'].lower()}, peaking {months} at "
            f"r = {top['best_r']:+.2f} over {top['n_months']} months. "
            f"And the background is the data.")
    return title, desc


# Below this many markets a sign test says nothing, so the commodity is not
# listed rather than listed with a meaningless p. Kept the same as the figure
# tools/coverage.py uses for the README, so the page and the repo agree.
MIN_MARKETS = 10
FINDINGS_MARKER = "<!--FINDINGS-->"


def findings(conn):
    """Per commodity: markets, how many agree on direction, and the p for that.

    The page spends its whole length showing one market and one commodity at a
    time, which demonstrates a method and states no result. This is the
    result - and stating it honestly means printing every commodity that was
    tried, not the one that came out best.
    """
    rows = conn.execute("""
        SELECT commodity,
               COUNT(*) AS n,
               SUM(CASE WHEN best_r > 0 THEN 1 ELSE 0 END) AS up
        FROM lags
        GROUP BY commodity
        HAVING n >= ?
    """, (MIN_MARKETS,)).fetchall()
    out = [{"commodity": r["commodity"], "n": r["n"], "up": r["up"],
            "agree": max(r["up"], r["n"] - r["up"]),
            "way": "up" if r["up"] >= r["n"] - r["up"] else "down",
            "p": lagmod.sign_test(r["up"], r["n"])}
           for r in rows]
    return sorted(out, key=lambda d: d["p"])


def findings_html(conn):
    """The findings section, built as a string of escaped HTML.

    Server-rendered rather than fetched: it is the one part of the page that
    should still be there with JavaScript switched off, because it is the part
    that says what the project found.
    """
    rows = findings(conn)
    if not rows:
        return ""
    cutoff = 0.05 / len(rows)
    survivors = [r for r in rows if r["p"] < cutoff]

    def fmt(p):
        return "1" if p >= 0.999 else f"{p:.0e}".replace("e-0", "e−").replace("e-", "e−")

    body = [
        '<section class="finding" id="finding">',
        "<h2>What survives being looked for</h2>",
        f"<p class=\"lede\">Testing {len(rows)} commodities is {len(rows)} chances to find "
        f"something, so the bar moves with the number of tries. Each market is its own "
        f"price series; the lag is chosen by the size of the correlation, which inflates "
        f"its magnitude but not its sign. So the question is how many markets agree on the "
        f"<em>direction</em>, against a Bonferroni threshold of "
        f"0.05&nbsp;/&nbsp;{len(rows)}&nbsp;=&nbsp;{fmt(cutoff)}.</p>",
        '<table class="finding-table">',
        "<thead><tr><th>Commodity</th><th>Markets</th><th>Agree</th>"
        "<th>p</th><th></th></tr></thead><tbody>",
    ]
    # Fragments built outside the f-strings: a backslash inside an f-string
    # expression is a syntax error before Python 3.12, and this has to run on
    # 3.11 too.
    row_open, badge = '<tr class="survives">', '<span class="badge strong">survives</span>'
    num = '<td class="num">'
    for r in rows:
        survives = r["p"] < cutoff
        body.append(
            (row_open if survives else "<tr>")
            + f"<td>{escape(r['commodity'])}</td>"
            + num + f"{r['n']}</td>"
            + num + f"{r['agree']} {escape(r['way'])}</td>"
            + num + f"{fmt(r['p'])}</td>"
            + "<td>" + (badge if survives else "") + "</td></tr>")
    body.append("</tbody></table>")
    if survivors:
        named = ", ".join(escape(s["commodity"]) for s in survivors)
        body.append(
            f"<p class=\"finding-note\"><strong>{named}</strong> clears it. Everything else in "
            f"the table is a coin landing where coins land, and printing all "
            f"{len(rows)} rows rather than the best one is the only honest way to show "
            f"that. Neighbouring markets share weather and onions travel by road, so these "
            f"are not independent trials — read the number as <em>this is not an artefact "
            f"of how the lag was chosen</em>, not as a significance claim.</p>")
    else:
        body.append('<p class="finding-note">Nothing clears it yet. With the backfill still '
                    'running that is the expected answer, and saying so is the point of '
                    'the table.</p>')
    body.append("</section>")
    return "\n".join(body)


def _meta(page, prop, value, attr="property"):
    """Replace one meta tag's content, leaving the rest of the file alone."""
    marker = f'<meta {attr}="{prop}" content="'
    i = page.find(marker)
    if i == -1:
        return page
    start = i + len(marker)
    end = page.find('"', start)
    # The attribute is double-quoted, so " has to go and ' does not; escaping
    # the apostrophe too would turn every "Ernakulam's" into "Ernakulam&#x27;s"
    # in anything that shows the raw tag.
    safe = escape(value, quote=False).replace('"', "&quot;")
    return page[:start] + safe + page[end:]


@app.get("/")
def index():
    """Serve the page, with the link preview resolved against this request.

    LinkedIn, Slack and X all read these tags without running any JavaScript,
    and several of them refuse a relative path outright - which is exactly how
    you end up with a blank card. The host is only knowable at request time,
    and the headline curve moves as the backfill grows, so both are filled in
    here rather than written into the file.
    """
    page = (Path(app.static_folder) / "index.html").read_text(encoding="utf-8")
    root = site_root()
    page = page.replace('content="/static/og.png"',
                        f'content="{root}/static/og.png"')
    page = page.replace('<meta property="og:url" content="/">',
                        f'<meta property="og:url" content="{root}/">')
    try:
        text = card_text(_conn())
    except sqlite3.OperationalError:
        text = None          # no database yet; the file's own copy still reads fine
    if text:
        page = _meta(page, "og:title", text[0])
        page = _meta(page, "og:description", text[1])
        page = _meta(page, "description", text[1], attr="name")
    try:
        section = findings_html(_conn())
    except sqlite3.OperationalError:
        section = ""         # a half-built database drops the section, not the page
    page = page.replace(FINDINGS_MARKER, section)
    return Response(page, mimetype="text/html")


@app.get("/health")
def health():
    conn = _conn()
    counts = {t: conn.execute(f"SELECT COUNT(*) c FROM {t}").fetchone()["c"]
              for t in ("prices", "weather", "lags")}
    return jsonify({
        "ok": True,
        "rows": counts,
        "wfp_release": db.get_meta(conn, "wfp_last_modified"),
        "attribution": ATTRIBUTION,
    })


@app.get("/api/commodities")
def commodities():
    conn = _conn()
    rows = conn.execute("""
        SELECT commodity, COUNT(*) n, MAX(date) latest
        FROM prices GROUP BY commodity ORDER BY n DESC
    """).fetchall()
    return jsonify([dict(r) for r in rows])


@app.get("/api/findings")
def findings_route():
    """The sign-test table the page renders, as data.

    Same numbers, same threshold, same function - so anyone who wants to
    check the claim on the page can fetch the arithmetic behind it rather
    than taking the rendered table's word for it.
    """
    rows = findings(_conn())
    cutoff = 0.05 / len(rows) if rows else None
    return jsonify({
        "method": "two-sided sign test on the direction of each market's "
                  "strongest curve, Bonferroni-corrected for the number of "
                  "commodities tested",
        "min_markets": MIN_MARKETS,
        "commodities_tested": len(rows),
        "threshold": cutoff,
        "caveat": "Neighbouring markets share weather and produce moves "
                  "between them, so these are not independent trials. The p "
                  "says the direction is not an artefact of how the lag was "
                  "chosen; it is not a significance claim.",
        "results": [dict(r, survives=(cutoff is not None and r["p"] < cutoff))
                    for r in rows],
    })


@app.get("/api/states")
def states():
    conn = _conn()
    rows = conn.execute("""
        SELECT admin1 AS state, COUNT(DISTINCT market) markets, COUNT(*) n
        FROM prices WHERE admin1 != '' GROUP BY admin1 ORDER BY n DESC
    """).fetchall()
    return jsonify([dict(r) for r in rows])


@app.get("/api/prices")
def prices():
    conn = _conn()
    where, args = ["price IS NOT NULL"], []
    for field, param in (("commodity", "commodity"), ("admin1", "state"),
                         ("market", "market"), ("pricetype", "pricetype")):
        val = request.args.get(param)
        if val:
            where.append(f"{field} = ?")
            args.append(val)
    limit = _int_arg("limit", 200, 1, MAX_LIMIT)
    rows = conn.execute(
        f"SELECT date, admin1, market, commodity, unit, pricetype, price, usdprice "
        f"FROM prices WHERE {' AND '.join(where)} ORDER BY date DESC LIMIT ?",
        (*args, limit)).fetchall()
    return jsonify([dict(r) for r in rows])


@app.get("/api/lag/<path:commodity>")
def lag(commodity):
    """The headline route: how long rain takes to reach this commodity's price.

    <path:> rather than <string:>, because commodity names contain slashes -
    'Sugar (jaggery/gur)' was a hard 404 on both the raw and the encoded form.
    """
    conn = _conn()
    state = request.args.get("state")
    sql = "SELECT * FROM lags WHERE commodity = ?"
    args = [commodity]
    if state:
        sql += " AND admin1 = ?"
        args.append(state)
    rows = conn.execute(sql + " ORDER BY ABS(best_r) DESC", args).fetchall()
    if not rows:
        return jsonify({"error": f"no lag curve for {commodity!r}"}), 404
    out = []
    for r in rows:
        d = dict(r)
        d["curve"] = json.loads(d["curve"])
        out.append(d)
    lags = [r["best_lag"] for r in rows]
    return jsonify({
        "commodity": commodity,
        "markets": len(out),
        "median_lag_months": sorted(lags)[len(lags) // 2],
        "caveat": "Correlation on de-trended monthly data. Not causation.",
        "results": out,
        "attribution": ATTRIBUTION,
    })


@app.get("/api/markets")
def markets():
    """Markets whose coordinate already has weather cached.

    The front end can only animate a market it has rain for, and the backfill
    is nightly and rate limited, so this is the authoritative list of what is
    actually playable today.
    """
    conn = _conn()
    rows = conn.execute("""
        SELECT l.market, l.admin1 AS state, l.latitude, l.longitude,
               COUNT(*)                                  AS commodities,
               SUM(l.confidence != 'noise')              AS signals,
               MAX(ABS(l.best_r))                        AS top_r
        FROM lags l
        GROUP BY l.market, l.admin1, l.latitude, l.longitude
        ORDER BY top_r DESC
    """).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        # Matched on market *and* state, to agree with the GROUP BY above. Two
        # states can hold a market of the same name - there is no Karnataka
        # Dindigul today, but the price file is refreshed nightly from a source
        # that keeps adding markets, and on the day one arrives, keying on the
        # name alone would give both rows the same commodity list.
        key = (r["market"], r["state"])
        best = conn.execute(
            "SELECT commodity, best_lag, best_r, confidence FROM lags "
            "WHERE market = ? AND admin1 = ? ORDER BY ABS(best_r) DESC LIMIT 1",
            key).fetchone()
        d["headline"] = dict(best) if best else None
        d["series"] = [dict(x) for x in conn.execute(
            "SELECT commodity, best_lag, best_r, confidence, n_months FROM lags "
            "WHERE market = ? AND admin1 = ? ORDER BY ABS(best_r) DESC", key)]
        out.append(d)
    return jsonify(out)


@app.get("/api/series/<market>/<path:commodity>")
def series(market, commodity):
    """Rain and price month by month - the pair the timeline animates.

    Every cached weather month is returned, not just the months that have a
    price. The rain record runs from 1965 and the price record usually starts
    after 2010; showing the whole thing is the honest version, and the gap is
    visible rather than hidden.
    """
    conn = _conn()
    curve = conn.execute(
        "SELECT * FROM lags WHERE market = ? AND commodity = ?",
        (market, commodity)).fetchone()
    if curve is None:
        return jsonify({"error": f"no curve for {commodity!r} in {market!r}"}), 404
    lat, lon = curve["latitude"], curve["longitude"]
    # One grouped pass over the market's own rows, then a join. Written as a
    # correlated subquery this ran 742 times and took 569 ms.
    rows = conn.execute("""
        WITH p AS (
            SELECT substr(date, 1, 7) AS month, AVG(price) AS price
            FROM prices
            WHERE market = ? AND commodity = ? AND pricetype = ? AND unit = ?
              AND price IS NOT NULL
            GROUP BY month
        )
        SELECT w.month, w.rain_mm, w.tmax_c, w.tmin_c, p.price
        FROM weather w
        LEFT JOIN p ON p.month = w.month
        WHERE w.latitude = ? AND w.longitude = ?
        ORDER BY w.month
    """, (market, commodity, curve["pricetype"], curve["unit"],
          lat, lon)).fetchall()
    months = [{"month": r["month"],
               "rain": r["rain_mm"],
               "tmax": r["tmax_c"],
               "price": round(r["price"], 2) if r["price"] is not None else None}
              for r in rows]
    rains = [m["rain"] for m in months if m["rain"] is not None]
    priced = [m["price"] for m in months if m["price"] is not None]
    return jsonify({
        "market": market,
        "commodity": commodity,
        "state": curve["admin1"],
        "latitude": lat,
        "longitude": lon,
        "unit": curve["unit"],
        "pricetype": curve["pricetype"],
        "lag": {"best_lag": curve["best_lag"], "best_r": curve["best_r"],
                "confidence": curve["confidence"], "n_months": curve["n_months"],
                "curve": json.loads(curve["curve"])},
        "scale": {"rain_max": max(rains) if rains else 0,
                  "price_min": min(priced) if priced else None,
                  "price_max": max(priced) if priced else None},
        "months": months,
        "caveat": "Correlation on de-trended monthly data. Not causation.",
        "attribution": ATTRIBUTION,
    })


@app.get("/api/weather")
def weather():
    conn = _conn()
    lat, lon = _float_arg("lat"), _float_arg("lon")
    if lat is None or lon is None:
        return jsonify({"error": "lat and lon required"}), 400
    rows = conn.execute(
        "SELECT month, rain_mm, tmax_c, tmin_c FROM weather "
        "WHERE latitude = ROUND(?,2) AND longitude = ROUND(?,2) ORDER BY month",
        (lat, lon)).fetchall()
    return jsonify([dict(r) for r in rows])


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000)
