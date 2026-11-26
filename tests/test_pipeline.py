"""Offline tests. No network: fixtures stand in for HDX and Open-Meteo."""
import gzip
import io
import json
import re
import sys
import types
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

import db                                    # noqa: E402
from analysis import lag                     # noqa: E402
from ingest import weather, wfp              # noqa: E402

WFP_CSV = """date,admin1,admin2,market,market_id,latitude,longitude,category,commodity,commodity_id,unit,priceflag,pricetype,currency,price,usdprice
#date,#adm1+name,#adm2+name,#loc+market+name,#loc+market+code,#geo+lat,#geo+lon,#item+type,#item+name,#item+code,#item+unit,#item+price+flag,#item+price+type,#currency,#value,#value+usd
2024-01-15,Delhi,Delhi,Delhi,934,28.67,77.22,vegetables,Onions,52,KG,actual,Retail,INR,"1,250",15.0
2024-02-15,Delhi,Delhi,Delhi,934,28.67,77.22,vegetables,Onions,52,KG,actual,Retail,INR,30,0.36
2024-03-15,Delhi,Delhi,Delhi,934,28.67,77.22,vegetables,Onions,52,KG,actual,Retail,INR,NA,
"""


@pytest.fixture
def conn(tmp_path):
    return db.connect(tmp_path / "test.db")


# --- WFP parsing -----------------------------------------------------------

def test_parse_skips_hxl_tag_row():
    rows = list(wfp.parse(WFP_CSV))
    assert all(r["date"].startswith("202") for r in rows)
    assert "#date" not in [r["date"] for r in rows]


def test_parse_strips_thousands_separator():
    rows = list(wfp.parse(WFP_CSV))
    assert rows[0]["price"] == 1250.0


def test_parse_drops_unpriced_rows():
    # the NA row carries no price and must not reach the database
    assert len(list(wfp.parse(WFP_CSV))) == 2


def test_parse_keeps_coordinates():
    row = next(iter(wfp.parse(WFP_CSV)))
    assert (row["latitude"], row["longitude"]) == (28.67, 77.22)


@pytest.mark.parametrize("raw,expected", [
    ("1,250", 1250.0), ("₹45", 45.0), ("", None), ("NA", None),
    ("NR", None), ("-", None), ("0", 0.0), ("12.5", 12.5),
])
def test_num_parser(raw, expected):
    assert wfp._num(raw) == expected


def test_load_is_idempotent(conn):
    wfp.load(conn, wfp.parse(WFP_CSV))
    wfp.load(conn, wfp.parse(WFP_CSV))
    assert conn.execute("SELECT COUNT(*) c FROM prices").fetchone()["c"] == 2


# --- surviving a bad minute at HDX -----------------------------------------
# These two requests are the only network a Render build makes. If one 502
# fails the build, the site stays down until somebody redeploys by hand - and
# the whole point of this repo is that nobody has to.

class _HTTPResp:
    def __init__(self, status, body="{}"):
        self.status_code, self.text = status, body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise wfp.requests.HTTPError(str(self.status_code), response=self)

    def json(self):
        return json.loads(self.text)


def _counting_get(monkeypatch, responses):
    """Hand back `responses` in order, counting the calls, sleeping instantly."""
    calls = {"n": 0}

    def fake(*a, **k):
        calls["n"] += 1
        out = responses[min(calls["n"] - 1, len(responses) - 1)]
        if isinstance(out, Exception):
            raise out
        return out

    monkeypatch.setattr(wfp.requests, "get", fake)
    monkeypatch.setattr(wfp.time, "sleep", lambda s: None)
    return calls


def test_a_gateway_error_is_retried_not_fatal(monkeypatch):
    calls = _counting_get(monkeypatch, [_HTTPResp(502), _HTTPResp(200, '{"ok":1}')])
    assert wfp.get("https://x").json() == {"ok": 1}
    assert calls["n"] == 2


def test_a_dropped_connection_is_retried(monkeypatch):
    calls = _counting_get(monkeypatch, [wfp.requests.ConnectionError("reset"),
                                        _HTTPResp(200, '{"ok":1}')])
    assert wfp.get("https://x").json() == {"ok": 1}
    assert calls["n"] == 2


def test_retries_eventually_give_up_and_raise(monkeypatch):
    calls = _counting_get(monkeypatch, [_HTTPResp(503)])
    with pytest.raises(wfp.requests.HTTPError):
        wfp.get("https://x", retries=2)
    assert calls["n"] == 3                     # the first try plus two retries


def test_a_404_is_not_retried(monkeypatch):
    """A withdrawn dataset is not going to come back in five seconds."""
    calls = _counting_get(monkeypatch, [_HTTPResp(404)])
    with pytest.raises(wfp.requests.HTTPError):
        wfp.get("https://x")
    assert calls["n"] == 1


def test_fetch_downloads_when_called_not_when_iterated(monkeypatch):
    """fetch() used to be a generator, so the download happened on the first
    next() - inside load()'s insert loop, where get() could not retry it."""
    _counting_get(monkeypatch, [_HTTPResp(200, WFP_CSV)])
    rows = wfp.fetch("https://x")              # no iteration yet
    assert len(list(rows)) == 2


# --- weather aggregation ---------------------------------------------------

def _full_month(year, month, days, rain, tmax, tmin):
    """A whole calendar month of daily rows. aggregate() drops short months."""
    import calendar
    n = calendar.monthrange(year, month)[1]
    pad = n - days
    return ([f"{year}-{month:02d}-{d:02d}" for d in range(1, n + 1)],
            rain + [0.0] * pad, tmax + [tmax[-1]] * pad, tmin + [tmin[-1]] * pad)


def test_aggregate_sums_rain_and_means_temperature():
    t1, r1, x1, n1 = _full_month(2024, 1, 2, [1.0, 2.5], [20.0, 30.0], [10.0, 12.0])
    t2, r2, x2, n2 = _full_month(2024, 2, 1, [10.0], [25.0], [15.0])
    out = weather.aggregate({"time": t1 + t2,
                             "precipitation_sum": r1 + r2,
                             "temperature_2m_max": x1 + x2,
                             "temperature_2m_min": n1 + n2})
    assert out["2024-01"][0] == 3.5          # summed
    assert out["2024-01"][1] == pytest.approx(29.68, abs=0.01)   # averaged
    assert out["2024-02"] == (10.0, 25.0, 15.0)


def test_aggregate_tolerates_nulls():
    days = [f"2024-01-{d:02d}" for d in range(1, 32)]
    daily = {"time": days,
             "precipitation_sum": [None, 4.0] + [None] * 29,
             "temperature_2m_max": [20.0] + [None] * 30,
             "temperature_2m_min": [None] * 31}
    out = weather.aggregate(daily)
    assert out["2024-01"][0] is None     # not every day had a reading
    assert out["2024-01"][1] == 20.0
    assert out["2024-01"][2] is None


def test_coordinates_ignores_rows_without_geo(conn):
    wfp.load(conn, wfp.parse(WFP_CSV))
    conn.execute("INSERT INTO prices (date,market,commodity,unit,pricetype,price) "
                 "VALUES ('2024-01-15','Nowhere','Rice','KG','Retail',10)")
    conn.commit()
    assert len(weather.coordinates(conn)) == 1


# --- lag maths -------------------------------------------------------------

def test_pearson_perfect_correlation():
    assert lag.pearson([1, 2, 3, 4], [2, 4, 6, 8]) == pytest.approx(1.0)


def test_pearson_perfect_inverse():
    assert lag.pearson([1, 2, 3, 4], [8, 6, 4, 2]) == pytest.approx(-1.0)


def test_pearson_returns_none_on_flat_series():
    assert lag.pearson([1, 2, 3], [5, 5, 5]) is None


def test_detrend_removes_a_pure_trend():
    values = [float(i) for i in range(50)]
    flat = lag.detrend(values)
    assert max(abs(v) for v in flat) < 1e-9


def test_detrend_preserves_a_cycle_on_top_of_a_trend():
    # inflation + seasonality: the trend must go, the wave must stay
    import math
    values = [i * 2 + 10 * math.sin(i / 3) for i in range(60)]
    flat = lag.detrend(values)
    assert max(flat) > 5 and min(flat) < -5


def test_curve_finds_a_planted_three_month_lag():
    months = [f"{2000 + i // 12}-{i % 12 + 1:02d}" for i in range(60)]
    rains = [(i * 37) % 100 for i in range(60)]
    prices = [0.0] * 3 + [float(r) for r in rains[:-3]]   # price copies rain, 3 late
    c = lag.curve(months, prices, rains)
    best = max((x for x in c if x["r"] is not None), key=lambda x: abs(x["r"]))
    assert best["lag"] == 3
    assert best["r"] > 0.9


def test_curve_reports_none_when_history_is_too_short():
    months = ["2024-01", "2024-02", "2024-03"]
    c = lag.curve(months, [1.0, 2.0, 3.0], [1.0, 2.0, 3.0])
    assert all(x["r"] is None for x in c)


def test_build_writes_a_curve_end_to_end(conn):
    rows = []
    for i in range(60):
        y, m = 2000 + i // 12, i % 12 + 1
        rain = (i * 37) % 100
        rows.append((y, m, rain))
    for i, (y, m, rain) in enumerate(rows):
        price = rows[i - 3][2] if i >= 3 else 0
        conn.execute(
            "INSERT OR REPLACE INTO prices (date,admin1,market,commodity,unit,"
            "pricetype,latitude,longitude,price) VALUES (?,?,?,?,?,?,?,?,?)",
            (f"{y}-{m:02d}-15", "Delhi", "Delhi", "Onions", "KG", "Retail",
             28.67, 77.22, float(price)))
        conn.execute("INSERT OR REPLACE INTO weather VALUES (?,?,?,?,?,?)",
                     (28.67, 77.22, f"{y}-{m:02d}", float(rain), 30.0, 20.0))
    conn.commit()

    assert lag.build(conn, verbose=False) == 1
    row = conn.execute("SELECT * FROM lags").fetchone()
    assert row["best_lag"] == 3
    assert len(json.loads(row["curve"])) == lag.MAX_LAG + 1


# --- API -------------------------------------------------------------------

def test_health_reports_row_counts(conn, monkeypatch, tmp_path):
    import app as application
    monkeypatch.setattr(application.db, "DB_PATH", tmp_path / "test.db")
    wfp.load(conn, wfp.parse(WFP_CSV))
    client = application.app.test_client()
    body = client.get("/health").get_json()
    assert body["ok"] is True
    assert body["rows"]["prices"] == 2
    assert "Open-Meteo" in body["attribution"]["weather"]


def test_lag_route_404s_for_unknown_commodity(conn, monkeypatch, tmp_path):
    import app as application
    monkeypatch.setattr(application.db, "DB_PATH", tmp_path / "test.db")
    client = application.app.test_client()
    assert client.get("/api/lag/Unobtainium").status_code == 404


# --- rate limiting (the constraint that actually shapes this project) ------

class _Resp:
    def __init__(self, status, headers=None):
        self.status_code, self.headers = status, headers or {}

    def raise_for_status(self):
        pass

    def json(self):
        days = [f"2024-01-{d:02d}" for d in range(1, 32)]
        return {"daily": {"time": days, "precipitation_sum": [1.0] * 31,
                          "temperature_2m_max": [20.0] * 31,
                          "temperature_2m_min": [10.0] * 31}}


def test_monthly_raises_ratelimited_on_429(monkeypatch):
    monkeypatch.setattr(weather.requests, "get", lambda *a, **k: _Resp(429))
    with pytest.raises(weather.RateLimited):
        weather.monthly(28.6, 77.2, retries=0)


def test_monthly_honours_short_retry_after(monkeypatch):
    calls = {"n": 0}

    def fake_get(*a, **k):
        calls["n"] += 1
        return _Resp(429, {"Retry-After": "1"}) if calls["n"] == 1 else _Resp(200)

    monkeypatch.setattr(weather.requests, "get", fake_get)
    monkeypatch.setattr(weather.time, "sleep", lambda s: None)
    assert weather.monthly(28.6, 77.2, retries=1)
    assert calls["n"] == 2


def test_monthly_gives_up_on_long_retry_after(monkeypatch):
    # a multi-hour Retry-After must not be slept through inside a CI job
    monkeypatch.setattr(weather.requests, "get",
                        lambda *a, **k: _Resp(429, {"Retry-After": "7200"}))
    with pytest.raises(weather.RateLimited):
        weather.monthly(28.6, 77.2, retries=1)


def test_backfill_stops_on_ratelimit_and_keeps_earlier_work(conn, monkeypatch):
    wfp.load(conn, wfp.parse(WFP_CSV))
    conn.execute("INSERT OR REPLACE INTO prices (date,admin1,market,commodity,unit,"
                 "pricetype,latitude,longitude,price) VALUES "
                 "('2024-01-15','TN','Madurai','Rice','KG','Retail',9.93,78.12,40)")
    conn.commit()
    seen = []

    def fake_monthly(lat, lon, **kw):
        seen.append((lat, lon))
        if len(seen) > 1:
            raise weather.RateLimited("429")
        return {"2024-01": (5.0, 30.0, 20.0)}

    monkeypatch.setattr(weather, "monthly", fake_monthly)
    monkeypatch.setattr(weather.time, "sleep", lambda s: None)
    written = weather.backfill(conn, verbose=False)
    assert written == 1                                  # first coord kept
    assert len(weather.pending(conn)) == 1               # second still queued


def test_pending_shrinks_as_coordinates_are_cached(conn):
    wfp.load(conn, wfp.parse(WFP_CSV))
    assert len(weather.pending(conn)) == 1
    conn.execute("INSERT INTO weather VALUES (28.67,77.22,'2024-01',1.0,30.0,20.0)")
    conn.commit()
    assert weather.pending(conn) == []


# --- confidence scoring ----------------------------------------------------

@pytest.mark.parametrize("r,n,expected", [
    (0.73, 30, "weak"),      # the tempting short-series result
    (0.39, 127, "strong"),
    (0.10, 127, "noise"),
    (None, 100, "noise"),
    (0.99, 10, "noise"),     # too few months to say anything
])
def test_confidence_labels(r, n, expected):
    assert lag.confidence(r, n) == expected


# --- regressions -----------------------------------------------------------
# One test per defect found in the audit. Each of these failed before its fix.

def test_curve_offsets_by_calendar_month_not_array_position():
    """88 of 118 real series have gaps. Stepping forward by index across a gap
    compares the wrong months: one Thiruvananthapuram tomato result moved from
    lag 1 r=+0.42 to lag 7 r=-0.42 once this was corrected."""
    months, rains, prices = [], [], []
    rain_at = {}
    for i in range(72):
        y, m = 2000 + i // 12, i % 12 + 1
        rain_at[i] = float((i * 37) % 100)
    for i in range(72):
        if 30 <= i < 36:                      # a six month hole, as the data has
            continue
        y, m = 2000 + i // 12, i % 12 + 1
        months.append(f"{y}-{m:02d}")
        rains.append(rain_at[i])
        prices.append(rain_at[i - 3] if i >= 3 else 0.0)
    c = lag.curve(months, prices, rains)
    best = max((x for x in c if x["r"] is not None), key=lambda x: abs(x["r"]))
    assert best["lag"] == 3
    assert best["r"] > 0.9


def _mixed_units(conn):
    for i in range(30):
        y, m = 2000 + i // 12, i % 12 + 1
        conn.execute(
            "INSERT OR REPLACE INTO prices (date,admin1,market,commodity,unit,"
            "pricetype,latitude,longitude,price) VALUES (?,?,?,?,?,?,?,?,?)",
            (f"{y}-{m:02d}-15", "Tamil Nadu", "Chennai", "Rice", "KG",
             "Retail", 13.08, 80.27, 23.0 + (i * 37) % 7))
        conn.execute(
            "INSERT OR REPLACE INTO prices (date,admin1,market,commodity,unit,"
            "pricetype,latitude,longitude,price) VALUES (?,?,?,?,?,?,?,?,?)",
            (f"{y}-{m:02d}-15", "Tamil Nadu", "Chennai", "Rice", "100 KG",
             "Wholesale", 13.08, 80.27, 1983.0 + (i * 37) % 7))
        conn.execute("INSERT OR REPLACE INTO weather VALUES (?,?,?,?,?,?)",
                     (13.08, 80.27, f"{y}-{m:02d}", float(i), 33.0, 24.0))
    conn.commit()


def test_dominant_series_prefers_retail_in_the_smallest_unit(conn):
    _mixed_units(conn)
    assert lag.dominant_series(conn, "Chennai", "Rice") == ("Retail", "KG")


def test_series_for_never_averages_across_units(conn):
    """AVG over both rows returned 834 for Chennai rice - the mean of a retail
    rupees-per-kilo price and a wholesale rupees-per-quintal one, which is not
    a price of anything."""
    _mixed_units(conn)
    _, prices, _ = lag.series_for(conn, "Chennai", "Rice")
    assert prices and max(prices) < 30        # not the 834 blended average


def test_aggregate_drops_a_part_finished_month():
    """ERA5 runs about five days behind, so the newest month always arrives
    short and would look unusually dry."""
    times, rain, tmax, tmin = [], [], [], []
    for day in range(1, 32):                            # complete January
        times.append(f"2024-01-{day:02d}")
        rain.append(1.0); tmax.append(30.0); tmin.append(20.0)
    for day in range(1, 10):                            # February cut off early
        times.append(f"2024-02-{day:02d}")
        rain.append(1.0); tmax.append(30.0); tmin.append(20.0)
    out = weather.aggregate({"time": times, "precipitation_sum": rain,
                             "temperature_2m_max": tmax,
                             "temperature_2m_min": tmin})
    assert "2024-01" in out
    assert "2024-02" not in out


def test_build_clears_curves_whose_pair_has_disappeared(conn):
    conn.execute("INSERT INTO lags (market,commodity,best_lag,best_r,n_months,"
                 "curve,confidence) VALUES ('Atlantis','Kelp',2,0.9,99,'[]','strong')")
    conn.commit()
    _mixed_units(conn)
    lag.build(conn, verbose=False)
    assert conn.execute("SELECT COUNT(*) c FROM lags WHERE market='Atlantis'"
                        ).fetchone()["c"] == 0


def test_build_records_which_series_the_curve_describes(conn):
    _mixed_units(conn)
    lag.build(conn, verbose=False)
    row = conn.execute("SELECT pricetype, unit FROM lags WHERE market='Chennai'"
                       ).fetchone()
    assert (row["pricetype"], row["unit"]) == ("Retail", "KG")


def _client(monkeypatch, tmp_path):
    import app as application
    monkeypatch.setattr(application.db, "DB_PATH", tmp_path / "test.db")
    return application.app.test_client()


# --- how surprised to be by a direction -----------------------------------

@pytest.mark.parametrize("up,total,expected", [
    (5, 10, 1.0),                 # as even as it gets
    (10, 10, 2 / 2 ** 10),        # all one way
    (0, 10, 2 / 2 ** 10),         # all the other way, same surprise
    (9, 10, 22 / 2 ** 10),        # 2 * (10 + 1) / 1024
    (0, 0, 1.0),                  # nothing to say about nothing
    (1, 1, 1.0),                  # one market is not evidence
])
def test_sign_test_against_hand_arithmetic(up, total, expected):
    assert lag.sign_test(up, total) == pytest.approx(expected)


def test_sign_test_is_symmetric_and_bounded():
    for n in range(1, 30):
        for k in range(n + 1):
            p = lag.sign_test(k, n)
            assert 0 < p <= 1.0
            assert p == pytest.approx(lag.sign_test(n - k, n))


@pytest.mark.parametrize("up,total,p", [
    (46, 48, 8.363e-12),
    (56, 58, 1.168e-14),
])
def test_a_lopsided_split_at_realistic_sizes(up, total, p):
    """Worked out independently rather than read off the implementation.
    These are the shapes the onion result has actually taken as the backfill
    grew, and the arithmetic has to be right at both."""
    assert lag.sign_test(up, total) == pytest.approx(p, rel=1e-3)


def test_the_readme_table_names_whatever_actually_survives(conn, tmp_path,
                                                           monkeypatch):
    """The generated block must follow the database, not a memory of it."""
    import tools.coverage as cov
    monkeypatch.setattr(cov, "MIN_MARKETS", 3)
    # one commodity every market agrees on, one that is a coin toss
    for i in range(12):
        conn.execute("INSERT INTO lags VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     (f"M{i}", "Onions", "S", 9.0 + i, 76.0, 3, 0.4, 100,
                      "[]", "strong", "Retail", "KG"))
        conn.execute("INSERT INTO lags VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     (f"M{i}", "Salt", "S", 9.0 + i, 76.0, 3,
                      0.4 if i % 2 else -0.4, 100, "[]", "weak", "Retail", "KG"))
    conn.commit()
    rows = {d[0]: d for d in cov.directions(conn)}
    assert rows["Onions"][1:3] == (12, 12)
    assert rows["Onions"][3] == pytest.approx(2 / 2 ** 12)
    assert rows["Salt"][3] == pytest.approx(1.0)
    body = cov.blocks(conn)["signs"]
    assert "**Onions**" in body and "survives" in body
    assert "Salt | 12" in body
    assert "**Salt**" not in body


# --- the findings section the page renders on the server ------------------

def _spread(conn, commodity, markets, up, confidence="weak"):
    """`markets` curves for one commodity, `up` of them pointing upward."""
    for i in range(markets):
        conn.execute("INSERT INTO lags VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     (f"M{i}", commodity, "S", 9.0 + i, 76.0, 3,
                      0.4 if i < up else -0.4, 100, "[]", confidence,
                      "Retail", "KG"))
    conn.commit()


def test_findings_rank_by_how_surprising_they_are(conn, monkeypatch, tmp_path):
    import app as application
    _spread(conn, "Onions", 12, 12)        # unanimous
    _spread(conn, "Rice", 12, 6)           # a coin toss
    _spread(conn, "Wheat", 12, 10)         # somewhere between
    monkeypatch.setattr(application, "MIN_MARKETS", 3)
    order = [f["commodity"] for f in application.findings(conn)]
    assert order == ["Onions", "Wheat", "Rice"]


def test_a_commodity_in_too_few_markets_is_left_out(conn, monkeypatch, tmp_path):
    """Eight markets all agreeing is p = 0.008 and happens by chance somewhere
    in a list this long, so it is not worth printing."""
    import app as application
    _spread(conn, "Onions", 12, 12)
    _spread(conn, "Saffron", 4, 4)
    assert {f["commodity"] for f in application.findings(conn)} == {"Onions"}


def test_the_section_names_only_what_clears_the_threshold(conn, monkeypatch,
                                                          tmp_path):
    import app as application
    _spread(conn, "Onions", 14, 14)
    _spread(conn, "Rice", 14, 7)
    monkeypatch.setattr(application, "MIN_MARKETS", 3)
    html = application.findings_html(conn)
    assert "survives" in html
    assert html.count('class="survives"') == 1
    assert "Onions" in html and "Rice" in html         # every row is printed
    assert "not as a significance claim" in html       # and so is the caveat


def test_the_section_escapes_a_commodity_name(conn, monkeypatch, tmp_path):
    """Names come out of the database and are written into HTML here, which is
    the one place in the project that does that."""
    import app as application
    _spread(conn, "<script>alert(1)</script>", 12, 12)
    monkeypatch.setattr(application, "MIN_MARKETS", 3)
    html = application.findings_html(conn)
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


def test_the_served_page_never_leaves_the_marker_behind(conn, monkeypatch,
                                                        tmp_path):
    """If the replacement ever silently misses, the comment ships to the
    visitor and the section does not. Both halves are worth asserting."""
    import app as application
    _spread(conn, "Onions", 12, 12, confidence="strong")
    monkeypatch.setattr(application, "MIN_MARKETS", 3)
    body = _client(monkeypatch, tmp_path).get("/").get_data(as_text=True)
    assert application.FINDINGS_MARKER not in body
    assert 'id="finding"' in body


def test_the_marker_is_still_in_the_file_to_be_replaced():
    """The other direction: somebody tidying index.html removes the comment,
    the replacement becomes a no-op, and the section quietly disappears."""
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    import app as application
    assert html.count(application.FINDINGS_MARKER) == 1


def test_a_database_with_no_curves_drops_the_section_not_the_page(
        conn, monkeypatch, tmp_path):
    """A first deploy mid-build must still serve a page."""
    import app as application
    r = _client(monkeypatch, tmp_path).get("/")
    assert r.status_code == 200
    body = r.get_data(as_text=True)
    assert application.FINDINGS_MARKER not in body
    assert 'id="finding"' not in body


def test_the_findings_route_serves_the_same_numbers_as_the_page(
        conn, monkeypatch, tmp_path):
    import app as application
    _spread(conn, "Onions", 14, 14)
    _spread(conn, "Rice", 14, 7)
    monkeypatch.setattr(application, "MIN_MARKETS", 3)
    body = _client(monkeypatch, tmp_path).get("/api/findings").get_json()
    assert body["commodities_tested"] == 2
    assert body["threshold"] == pytest.approx(0.05 / 2)
    by = {r["commodity"]: r for r in body["results"]}
    assert by["Onions"]["survives"] is True
    assert by["Rice"]["survives"] is False
    assert by["Onions"]["p"] == pytest.approx(lag.sign_test(14, 14))
    assert "not a significance claim" in body["caveat"]


def test_the_findings_route_survives_an_empty_database(conn, monkeypatch,
                                                       tmp_path):
    body = _client(monkeypatch, tmp_path).get("/api/findings").get_json()
    assert body["results"] == [] and body["threshold"] is None


def test_the_page_and_the_readme_use_the_same_cutoff():
    """Two copies of the same rule, in app.py and tools/coverage.py. They
    disagreeing would mean the site and the repo claim different things."""
    import app as application
    import tools.coverage as cov
    assert application.MIN_MARKETS == cov.MIN_MARKETS


# --- what a wrong address and a scanner get -------------------------------
# A portfolio link gets pasted into places that mangle it, and a public URL
# gets scanned. Neither should be the moment the site stops looking finished.

def test_a_wrong_page_is_the_sites_own_404(conn, monkeypatch, tmp_path):
    """Flask's default is unstyled Times New Roman on white, which is a poor
    thing for a stale link to lead to."""
    r = _client(monkeypatch, tmp_path).get("/no-such-page")
    assert r.status_code == 404
    body = r.get_data(as_text=True)
    assert "text/html" in r.headers["Content-Type"]
    assert "No such page" in body
    assert '/static/css/app.css' in body        # it is styled like the site
    assert 'href="/"' in body                   # and offers the way back
    assert "Not Found" not in body              # not Flask's default


def test_a_wrong_api_route_answers_in_json(conn, monkeypatch, tmp_path):
    """An HTML 404 to something calling /api/ is a parse error at the far end."""
    r = _client(monkeypatch, tmp_path).get("/api/nope")
    assert r.status_code == 404
    body = r.get_json()
    assert body["error"] == "no such route"
    assert "/api/markets" in body["routes"]


def test_the_404_escapes_what_it_echoes(conn, monkeypatch, tmp_path):
    """The page prints nothing from the URL, and must keep not doing so."""
    r = _client(monkeypatch, tmp_path).get("/<script>alert(1)</script>")
    assert r.status_code == 404
    assert "<script>alert(1)</script>" not in r.get_data(as_text=True)


@pytest.mark.parametrize("path", ["/", "/health", "/api/commodities", "/nope"])
def test_security_headers_on_every_response(conn, monkeypatch, tmp_path, path):
    r = _client(monkeypatch, tmp_path).get(path)
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert r.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
    assert "geolocation=()" in r.headers["Permissions-Policy"]
    assert "default-src 'self'" in r.headers["Content-Security-Policy"]


def test_the_policy_has_no_escape_hatch_in_it(conn, monkeypatch, tmp_path):
    """'unsafe-inline' or 'unsafe-eval' would make the header decorative.
    It is only strict because the front end has no inline script or style,
    so this fails the moment somebody adds one and loosens the policy."""
    csp = _client(monkeypatch, tmp_path).get("/").headers["Content-Security-Policy"]
    assert "unsafe-inline" not in csp
    assert "unsafe-eval" not in csp
    assert "object-src 'none'" in csp
    # Framing is allowed from a GitHub Pages portfolio and nowhere else. A
    # bare `frame-ancestors *`, or the directive going missing, is the slip
    # this is here to catch.
    assert "frame-ancestors 'self' https://*.github.io" in csp


def test_the_page_carries_no_inline_script_or_style():
    """The other half of the policy above: if this stops being true the
    header starts blocking the real page rather than an attacker's."""
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    body = re.sub(r"<!--.*?-->", "", html, flags=re.S)
    assert re.search(r"<script(?![^>]*\ssrc=)", body) is None, "inline <script>"
    assert "<style" not in body, "inline <style>"
    assert re.search(r"\sstyle=", body) is None, "style= attribute"


def test_negative_limit_does_not_dump_the_whole_table(conn, monkeypatch, tmp_path):
    """min(-1, 5000) is -1, and SQLite reads LIMIT -1 as unlimited: ?limit=-1
    returned all 216,151 rows in a 28 MB response, a thousand times the default."""
    wfp.load(conn, wfp.parse(WFP_CSV))
    body = _client(monkeypatch, tmp_path).get("/api/prices?limit=-1").get_json()
    assert 0 < len(body) <= 2


def test_limit_is_capped_at_the_maximum(conn, monkeypatch, tmp_path):
    import app as application
    wfp.load(conn, wfp.parse(WFP_CSV))
    assert application.MAX_LIMIT == 2000
    r = _client(monkeypatch, tmp_path).get("/api/prices?limit=999999")
    assert r.status_code == 200


@pytest.mark.parametrize("query", ["limit=abc", "limit=1.5", "limit=%20"])
def test_unparseable_limit_is_a_400_not_a_500(conn, monkeypatch, tmp_path, query):
    r = _client(monkeypatch, tmp_path).get(f"/api/prices?{query}")
    assert r.status_code == 400
    assert "whole number" in r.get_json()["error"]


@pytest.mark.parametrize("query", ["lat=abc&lon=77", "lat=28.6&lon=east"])
def test_unparseable_coordinates_are_a_400_not_a_500(conn, monkeypatch, tmp_path,
                                                     query):
    r = _client(monkeypatch, tmp_path).get(f"/api/weather?{query}")
    assert r.status_code == 400


def test_commodity_names_containing_a_slash_are_reachable(conn, monkeypatch,
                                                          tmp_path):
    """'Sugar (jaggery/gur)' 404d on both the raw and the %2F-encoded form,
    so that commodity had no route at all."""
    conn.execute("INSERT INTO lags (market,commodity,admin1,best_lag,best_r,"
                 "n_months,curve,confidence) VALUES "
                 "('Delhi','Sugar (jaggery/gur)','Delhi',3,0.4,120,'[]','weak')")
    conn.commit()
    r = _client(monkeypatch, tmp_path).get("/api/lag/Sugar (jaggery/gur)")
    assert r.status_code == 200
    assert r.get_json()["markets"] == 1


def test_responses_carry_cors_headers(conn, monkeypatch, tmp_path):
    r = _client(monkeypatch, tmp_path).get("/health")
    assert r.headers["Access-Control-Allow-Origin"] == "*"


def test_migrate_adds_columns_to_a_database_built_before_them(tmp_path):
    """The real file is 55 MB and costs a night of rate-limited calls to
    rebuild, so schema changes have to reach a live copy."""
    import sqlite3
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE lags (market TEXT, commodity TEXT, admin1 TEXT,"
                " latitude REAL, longitude REAL, best_lag INTEGER, best_r REAL,"
                " n_months INTEGER, curve TEXT, confidence TEXT,"
                " PRIMARY KEY (market, commodity))")
    old.commit(); old.close()
    c = db.connect(path)
    cols = [r["name"] for r in c.execute("PRAGMA table_info(lags)")]
    assert cols[-2:] == ["pricetype", "unit"]


def test_connection_is_closed_after_each_request(conn, monkeypatch, tmp_path):
    """Leaving connections to the collector left 18 handles open on a 55 MB
    file after a few hundred requests."""
    import os
    wfp.load(conn, wfp.parse(WFP_CSV))
    client = _client(monkeypatch, tmp_path)

    target = str(tmp_path / "test.db")

    def handles():
        out = 0
        for fd in os.listdir("/proc/self/fd"):
            try:
                if os.readlink(f"/proc/self/fd/{fd}") == target:
                    out += 1
            except OSError:
                pass
        return out

    client.get("/api/prices?limit=1")
    before = handles()
    for _ in range(40):
        client.get("/api/prices?limit=1")
    assert handles() == before


def test_missing_database_is_a_503_not_a_500(monkeypatch, tmp_path):
    import app as application
    monkeypatch.setattr(application.db, "DB_PATH", tmp_path / "absent.db")
    r = application.app.test_client().get("/health")
    assert r.status_code == 503
    assert r.get_json()["error"] == "database not available"


def test_detrend_fits_against_elapsed_months_not_positions():
    """With a gap in the series those are different lines, and the trend being
    removed is a trend in time."""
    times = [0, 1, 2, 3, 20, 21, 22, 23]      # a sixteen month hole
    values = [float(t) * 3 for t in times]    # perfectly linear in time
    assert max(abs(v) for v in lag.detrend(values, times)) < 1e-9
    assert max(abs(v) for v in lag.detrend(values)) > 1.0   # positions: not flat


def test_a_month_with_no_rain_readings_is_unknown_not_zero():
    """Storing it as 0 mm reads as a bone-dry month and goes straight into
    the correlation."""
    days = [f"2024-01-{d:02d}" for d in range(1, 32)]
    out = weather.aggregate({"time": days,
                             "precipitation_sum": [None] * 31,
                             "temperature_2m_max": [30.0] * 31,
                             "temperature_2m_min": [20.0] * 31})
    assert out["2024-01"][0] is None
    assert out["2024-01"][1] == 30.0


def test_a_complete_month_still_reports_its_total():
    days = [f"2024-01-{d:02d}" for d in range(1, 32)]
    out = weather.aggregate({"time": days,
                             "precipitation_sum": [2.0] * 31,
                             "temperature_2m_max": [30.0] * 31,
                             "temperature_2m_min": [20.0] * 31})
    assert out["2024-01"][0] == 62.0


# --- the two routes the front end runs on ----------------------------------
# /api/markets fills the pickers, /api/series drives the scrubber, the charts
# and the rain in the background. If either shifts shape the page goes blank.

MONTHS = 24
UNPRICED = 6          # the rain record starts before the price record


def _market(conn, market, state, lat, lon, commodity, *, unit="KG",
            pricetype="Retail", best_lag=3, best_r=0.5):
    """One market: cached rain for every month, prices for the later ones."""
    for i in range(MONTHS):
        y, m = 2020 + i // 12, i % 12 + 1
        conn.execute("INSERT OR REPLACE INTO weather VALUES (?,?,?,?,?,?)",
                     (lat, lon, f"{y}-{m:02d}", float(i * 10), 33.0, 24.0))
        if i >= UNPRICED:
            conn.execute(
                "INSERT OR REPLACE INTO prices (date,admin1,market,commodity,unit,"
                "pricetype,latitude,longitude,price) VALUES (?,?,?,?,?,?,?,?,?)",
                (f"{y}-{m:02d}-15", state, market, commodity, unit, pricetype,
                 lat, lon, 20.0 + i))
    conn.execute(
        "INSERT OR REPLACE INTO lags (market,commodity,admin1,latitude,longitude,"
        "best_lag,best_r,n_months,curve,confidence,pricetype,unit) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (market, commodity, state, lat, lon, best_lag, best_r,
         MONTHS - UNPRICED, "[]", "strong", pricetype, unit))
    conn.commit()


def test_index_serves_the_page_itself(monkeypatch, tmp_path):
    body = _client(monkeypatch, tmp_path).get("/").get_data(as_text=True)
    assert 'id="hero"' in body and "app.js" in body


def test_index_rewrites_the_preview_image_to_an_absolute_url(monkeypatch,
                                                             tmp_path):
    """LinkedIn and Slack fetch og:image without running any JavaScript, and
    reject a relative path - which is how a share ends up as a blank card."""
    body = _client(monkeypatch, tmp_path).get("/").get_data(as_text=True)
    assert 'content="/static/og.png"' not in body
    assert 'content="http://localhost/static/og.png"' in body
    assert 'content="http://localhost/"' in body                  # og:url too


def test_the_card_is_https_behind_rendersproxy(monkeypatch, tmp_path):
    """Render terminates TLS at its proxy and reaches the container over plain
    HTTP, so request.url_root says http. Gunicorn would normally repair that
    from X-Forwarded-Proto, but it only trusts that header from 127.0.0.1 and
    the proxy is not on 127.0.0.1 - so an https page would advertise an http
    card, and LinkedIn drops mixed-content images. RENDER_EXTERNAL_URL comes
    from the platform, not from a client, so it needs no trust decision."""
    monkeypatch.setenv("RENDER_EXTERNAL_URL",
                       "https://monsoon-to-plate.onrender.com")
    body = _client(monkeypatch, tmp_path).get("/").get_data(as_text=True)
    assert 'content="https://monsoon-to-plate.onrender.com/static/og.png"' in body
    assert 'content="https://monsoon-to-plate.onrender.com/"' in body
    assert "http://localhost" not in body


def test_a_trailing_slash_on_the_env_var_does_not_double_up(monkeypatch,
                                                            tmp_path):
    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://example.org/")
    body = _client(monkeypatch, tmp_path).get("/").get_data(as_text=True)
    assert 'content="https://example.org/static/og.png"' in body
    assert "//static" not in body


def test_a_real_https_request_wins_over_the_env_var(monkeypatch, tmp_path):
    """A custom domain still reaches the app as https. Whatever the visitor
    actually typed is more canonical than the onrender.com fallback."""
    monkeypatch.setenv("RENDER_EXTERNAL_URL",
                       "https://monsoon-to-plate.onrender.com")
    body = (_client(monkeypatch, tmp_path)
            .get("/", base_url="https://monsoon.example.in")
            .get_data(as_text=True))
    assert 'content="https://monsoon.example.in/static/og.png"' in body
    assert "onrender.com" not in body


def test_the_preview_image_the_card_points_at_actually_exists(monkeypatch,
                                                              tmp_path):
    """An og:image URL that 404s is the same blank card as no og:image."""
    r = _client(monkeypatch, tmp_path).get("/static/og.png")
    assert r.status_code == 200
    assert r.mimetype == "image/png"


def test_markets_lists_each_market_once_with_its_own_commodities(
        conn, monkeypatch, tmp_path):
    _market(conn, "Ernakulam", "Kerala", 9.98, 76.28, "Onions")
    _market(conn, "Ernakulam", "Kerala", 9.98, 76.28, "Rice", best_r=0.2)
    _market(conn, "Dindigul", "Tamil Nadu", 10.36, 77.98, "Sugar", best_r=0.3)
    body = _client(monkeypatch, tmp_path).get("/api/markets").get_json()
    assert [m["market"] for m in body] == ["Ernakulam", "Dindigul"]   # by top_r
    assert body[0]["commodities"] == 2
    assert {s["commodity"] for s in body[1]["series"]} == {"Sugar"}


def test_markets_headline_is_the_strongest_curve_in_that_market(
        conn, monkeypatch, tmp_path):
    _market(conn, "Ernakulam", "Kerala", 9.98, 76.28, "Rice", best_r=0.11)
    _market(conn, "Ernakulam", "Kerala", 9.98, 76.28, "Onions", best_r=-0.64)
    body = _client(monkeypatch, tmp_path).get("/api/markets").get_json()
    assert body[0]["headline"]["commodity"] == "Onions"      # strongest, not first


def test_markets_keeps_two_states_sharing_a_market_name_apart(
        conn, monkeypatch, tmp_path):
    """The rows are grouped by market *and* state, so the commodity list has to
    be looked up the same way. Keyed on the name alone, both rows came back
    holding both states' commodities."""
    _market(conn, "Kollam", "Kerala", 8.89, 76.59, "Onions")
    _market(conn, "Kollam", "Karnataka", 15.35, 75.14, "Rice", best_r=0.3)
    body = _client(monkeypatch, tmp_path).get("/api/markets").get_json()
    by_state = {m["state"]: m for m in body}
    assert {s["commodity"] for s in by_state["Kerala"]["series"]} == {"Onions"}
    assert {s["commodity"] for s in by_state["Karnataka"]["series"]} == {"Rice"}
    assert by_state["Karnataka"]["headline"]["commodity"] == "Rice"


def test_markets_is_empty_not_an_error_before_the_first_build(
        conn, monkeypatch, tmp_path):
    assert _client(monkeypatch, tmp_path).get("/api/markets").get_json() == []


def test_series_returns_every_cached_rain_month_not_only_priced_ones(
        conn, monkeypatch, tmp_path):
    """The gap between a rain record that starts in 1965 and a price record
    that starts after 2010 is the honest part of the chart, so the route sends
    the unpriced months through with a null price rather than dropping them."""
    _market(conn, "Ernakulam", "Kerala", 9.98, 76.28, "Onions")
    body = _client(monkeypatch, tmp_path).get(
        "/api/series/Ernakulam/Onions").get_json()
    assert len(body["months"]) == MONTHS
    assert [m["price"] for m in body["months"][:UNPRICED]] == [None] * UNPRICED
    assert body["months"][UNPRICED]["price"] == 26.0
    assert [m["month"] for m in body["months"]] == sorted(
        m["month"] for m in body["months"])


def test_series_scale_covers_only_the_months_that_have_readings(
        conn, monkeypatch, tmp_path):
    _market(conn, "Ernakulam", "Kerala", 9.98, 76.28, "Onions")
    scale = _client(monkeypatch, tmp_path).get(
        "/api/series/Ernakulam/Onions").get_json()["scale"]
    assert scale["rain_max"] == (MONTHS - 1) * 10
    assert scale["price_min"] == 26.0          # not 0 from the unpriced months
    assert scale["price_max"] == 20.0 + MONTHS - 1


def test_series_reads_the_unit_its_curve_was_built_from(
        conn, monkeypatch, tmp_path):
    """Retail rupees-per-kilo and wholesale rupees-per-quintal sit in the same
    table. Averaged together, Chennai rice came out at 834 - a price of nothing."""
    _market(conn, "Chennai", "Tamil Nadu", 13.08, 80.27, "Rice")
    for i in range(UNPRICED, MONTHS):          # the same months, wholesale
        y, m = 2020 + i // 12, i % 12 + 1
        conn.execute(
            "INSERT OR REPLACE INTO prices (date,admin1,market,commodity,unit,"
            "pricetype,latitude,longitude,price) VALUES (?,?,?,?,?,?,?,?,?)",
            (f"{y}-{m:02d}-15", "Tamil Nadu", "Chennai", "Rice", "100 KG",
             "Wholesale", 13.08, 80.27, 1983.0 + i))
    conn.commit()
    body = _client(monkeypatch, tmp_path).get(
        "/api/series/Chennai/Rice").get_json()
    assert body["unit"] == "KG" and body["pricetype"] == "Retail"
    assert body["scale"]["price_max"] < 100


def test_series_reaches_a_commodity_whose_name_contains_a_slash(
        conn, monkeypatch, tmp_path):
    _market(conn, "Dindigul", "Tamil Nadu", 10.36, 77.98, "Sugar (jaggery/gur)")
    r = _client(monkeypatch, tmp_path).get(
        "/api/series/Dindigul/Sugar (jaggery/gur)")
    assert r.status_code == 200
    assert r.get_json()["commodity"] == "Sugar (jaggery/gur)"


@pytest.mark.parametrize("path", [
    "/api/series/Ernakulam/Unobtainium",        # market exists, commodity does not
    "/api/series/Atlantis/Onions",              # neither does
])
def test_series_404s_when_there_is_no_curve(conn, monkeypatch, tmp_path, path):
    _market(conn, "Ernakulam", "Kerala", 9.98, 76.28, "Onions")
    r = _client(monkeypatch, tmp_path).get(path)
    assert r.status_code == 404
    assert "no curve" in r.get_json()["error"]


# --- deploying from an empty checkout --------------------------------------
# The database is about 70 MB and is not in git, so everything below is what stands
# between a fresh clone and a site with data in it.

def _priced(conn, market, state, lat, lon, months, commodity="Onions"):
    for i in range(months):
        y, m = 2000 + i // 12, i % 12 + 1
        conn.execute(
            "INSERT OR REPLACE INTO prices (date,admin1,market,commodity,unit,"
            "pricetype,latitude,longitude,price) VALUES (?,?,?,?,?,?,?,?,?)",
            (f"{y}-{m:02d}-15", state, market, commodity, "KG", "Retail",
             lat, lon, 20.0 + i))
    conn.commit()


def test_backfill_queue_spreads_across_states_before_it_goes_deep(conn):
    """Sorted by latitude the backfill walks up from the southern tip, and a
    month of rate-limited work buys you two states. One per state, round
    robin, means a month buys you the country."""
    from ingest import weather as w
    _priced(conn, "Kochi", "Kerala", 9.98, 76.28, 300)
    _priced(conn, "Kollam", "Kerala", 8.89, 76.59, 290)
    _priced(conn, "Madurai", "Tamil Nadu", 9.93, 78.12, 280)
    _priced(conn, "Delhi", "Delhi", 28.67, 77.22, 270)      # furthest north
    states = [c["state"] for c in w.coordinates(conn)]
    assert states[:3] == ["Kerala", "Tamil Nadu", "Delhi"]  # one each, then seconds
    assert states[3] == "Kerala"


def test_backfill_queue_takes_the_longest_history_in_each_state_first(conn):
    from ingest import weather as w
    _priced(conn, "Short", "Kerala", 9.0, 76.0, 40)
    _priced(conn, "Long", "Kerala", 10.0, 76.5, 300)
    assert [c["months"] for c in w.coordinates(conn)] == [300, 40]


def test_seed_round_trips_through_a_gzipped_csv(conn, tmp_path):
    from ingest import seed
    conn.execute("INSERT INTO weather VALUES (9.98,76.28,'2024-01',123.4,33.1,24.2)")
    conn.execute("INSERT INTO weather VALUES (9.98,76.28,'2024-02',NULL,33.0,NULL)")
    conn.commit()
    path = tmp_path / "seed.csv.gz"
    assert seed.export(conn, path, verbose=False) == 2

    import db as database
    fresh = database.connect(tmp_path / "fresh.db")
    assert seed.load(fresh, path, verbose=False) == 2
    rows = fresh.execute("SELECT * FROM weather ORDER BY month").fetchall()
    assert (rows[0]["rain_mm"], rows[0]["tmax_c"]) == (123.4, 33.1)
    assert rows[1]["rain_mm"] is None and rows[1]["tmin_c"] is None   # not 0.0


def test_seed_never_overwrites_fresher_rows(conn, tmp_path):
    """The checked-in file is a floor, not the truth. A live database that has
    caught up past it must not be dragged backwards by a redeploy."""
    from ingest import seed
    path = tmp_path / "seed.csv.gz"
    conn.execute("INSERT INTO weather VALUES (9.98,76.28,'2024-01',100.0,33.0,24.0)")
    conn.commit()
    seed.export(conn, path, verbose=False)
    conn.execute("UPDATE weather SET rain_mm = 999.0")      # a later backfill
    conn.commit()
    seed.load(conn, path, verbose=False)
    assert conn.execute("SELECT rain_mm FROM weather").fetchone()["rain_mm"] == 999.0


def test_seed_export_is_byte_identical_when_nothing_changed(conn, tmp_path):
    """gzip stamps the clock into its header unless told not to, which would
    make every nightly run look like a change to git."""
    from ingest import seed
    conn.execute("INSERT INTO weather VALUES (9.98,76.28,'2024-01',1.0,2.0,3.0)")
    conn.commit()
    a, b = tmp_path / "a.gz", tmp_path / "b.gz"
    seed.export(conn, a, verbose=False)
    seed.export(conn, b, verbose=False)
    assert a.read_bytes() == b.read_bytes()


def test_export_never_writes_negative_zero(conn, tmp_path):
    """A Himalayan December has tmin around -0.04. It rounds to -0.0, and
    "%g" writes that as "-0"."""
    from ingest import seed
    path = tmp_path / "seed.csv.gz"
    conn.execute("INSERT INTO weather VALUES (31.1,77.17,'1987-12',1.7,15.3,-0.04)")
    conn.commit()
    seed.export(conn, path, verbose=False)
    body = gzip.open(path, "rt").read()
    assert "-0" not in body, body


def test_export_load_export_is_byte_identical(conn, tmp_path):
    """The nightly job exports the seed, and a run that started from an evicted
    cache has loaded that very file first. If the two disagree by so much as a
    character, the job commits - and redeploys the site - for nothing."""
    from ingest import seed
    first, second = tmp_path / "1.csv.gz", tmp_path / "2.csv.gz"
    conn.executemany("INSERT INTO weather VALUES (?,?,?,?,?,?)", [
        (31.1, 77.17, "1987-12", 1.7, 15.3, -0.04),     # rounds to negative zero
        (9.98, 76.28, "2024-01", 100.0, 33.0, 24.0),
        (28.67, 77.22, "2024-02", 0.0, 25.5, None),     # a plain zero, and a gap
    ])
    conn.commit()
    seed.export(conn, first, verbose=False)

    reloaded = db.connect(tmp_path / "round-trip.db")
    seed.load(reloaded, first, verbose=False)
    seed.export(reloaded, second, verbose=False)

    assert first.read_bytes() == second.read_bytes(), (
        gzip.open(first, "rt").read(), gzip.open(second, "rt").read())


def test_missing_seed_is_not_an_error(conn, tmp_path):
    from ingest import seed
    assert seed.load(conn, tmp_path / "absent.csv.gz", verbose=False) == 0


def test_bootstrap_leaves_an_already_built_database_alone(conn, monkeypatch,
                                                          tmp_path):
    """Render reruns the build on every deploy. A CSS change must not trigger
    a 25 MB download."""
    import bootstrap
    monkeypatch.setattr(bootstrap.db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(bootstrap, "artifact_url", _no_artifact)
    _market(conn, "Ernakulam", "Kerala", 9.98, 76.28, "Onions")

    def explode(*a, **k):
        raise AssertionError("bootstrap went to the network on a warm database")

    monkeypatch.setattr(bootstrap.wfp, "resolve", explode)
    monkeypatch.setattr(bootstrap.wfp, "fetch", explode)
    monkeypatch.setattr(sys, "argv", ["bootstrap.py"])
    assert bootstrap.main() == 0


def test_bootstrap_fails_loudly_rather_than_serving_an_empty_site(
        conn, monkeypatch, tmp_path):
    """A build that produces no curves has to fail, or Render happily puts a
    site live that answers every route with an empty list."""
    import bootstrap
    monkeypatch.setattr(bootstrap.db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(bootstrap, "artifact_url", _no_artifact)
    monkeypatch.setattr(bootstrap.seed, "load", lambda *a, **k: 0)
    monkeypatch.setattr(bootstrap.wfp, "resolve",
                        lambda: ("http://example.invalid/x.csv", "rel"))
    monkeypatch.setattr(bootstrap.wfp, "fetch", lambda url: iter(()))
    monkeypatch.setattr(sys, "argv", ["bootstrap.py"])
    assert bootstrap.main() == 1


# --- the prebuilt database the nightly job publishes -----------------------
# A deploy would rather download eleven megabytes than reassemble seventy, but
# only if every way that download can go wrong ends with the build rebuilding
# from the seed instead of putting up an empty site. These are those ways.

def _no_artifact():
    """Stand-in for artifact_url in tests that must not reach the network.

    Needed because GITHUB_REPOSITORY is set while these very tests run in CI,
    so the real function would resolve to a real URL and try it.
    """
    return None


def _serve(monkeypatch, payload):
    """Make the next urlopen return `payload`, or raise it if it is an error."""
    import bootstrap

    def fake(req, timeout=None):
        if isinstance(payload, Exception):
            raise payload
        return io.BytesIO(payload)

    monkeypatch.setattr(bootstrap.urllib.request, "urlopen", fake)


def _built_db(tmp_path, name="source.db"):
    """A small but genuinely servable database, as bytes."""
    path = tmp_path / name
    c = db.connect(path)
    c.execute("INSERT INTO lags VALUES "
              "('Ernakulam','Onions','Kerala',9.98,76.28,4,0.42,118,'[]',"
              "'strong','Retail','KG')")
    c.commit()
    c.close()
    return path.read_bytes()


@pytest.mark.parametrize("remote,expected", [
    ("https://github.com/soumyadip-admin/monsoon-to-plate.git", "soumyadip-admin/monsoon-to-plate"),
    ("https://github.com/soumyadip-admin/monsoon-to-plate", "soumyadip-admin/monsoon-to-plate"),
    ("git@github.com:soumyadip-admin/monsoon-to-plate.git", "soumyadip-admin/monsoon-to-plate"),
    ("ssh://git@github.com/owner/repo.git", "owner/repo"),
])
def test_repo_slug_reads_a_remote(monkeypatch, remote, expected):
    import bootstrap
    for var in ("MONSOON_DB_REPO", "RENDER_GIT_REPO_SLUG", "GITHUB_REPOSITORY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(bootstrap.subprocess, "run",
                        lambda *a, **k: types.SimpleNamespace(stdout=remote))
    assert bootstrap.repo_slug() == expected


def test_repo_slug_prefers_the_platform_variable(monkeypatch):
    """Render sets this during the build, and it is right even when the
    checkout has no remote at all."""
    import bootstrap
    monkeypatch.delenv("MONSOON_DB_REPO", raising=False)
    monkeypatch.setenv("RENDER_GIT_REPO_SLUG", "owner/repo")
    monkeypatch.setattr(bootstrap.subprocess, "run",
                        lambda *a, **k: types.SimpleNamespace(stdout=""))
    assert bootstrap.repo_slug() == "owner/repo"


def test_repo_slug_is_none_when_there_is_nothing_to_go_on(monkeypatch):
    import bootstrap
    for var in ("MONSOON_DB_REPO", "RENDER_GIT_REPO_SLUG", "GITHUB_REPOSITORY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(bootstrap.subprocess, "run",
                        lambda *a, **k: types.SimpleNamespace(stdout=""))
    assert bootstrap.repo_slug() is None


def test_artifact_url_points_at_the_rolling_release(monkeypatch):
    import bootstrap
    monkeypatch.delenv("MONSOON_DB_URL", raising=False)
    monkeypatch.setenv("RENDER_GIT_REPO_SLUG", "owner/repo")
    assert bootstrap.artifact_url() == (
        "https://github.com/owner/repo/releases/download/db-latest/monsoon.db.gz")


def test_an_explicit_url_wins(monkeypatch):
    import bootstrap
    monkeypatch.setenv("RENDER_GIT_REPO_SLUG", "owner/repo")
    monkeypatch.setenv("MONSOON_DB_URL", "https://example.com/mine.db")
    assert bootstrap.artifact_url() == "https://example.com/mine.db"


def test_servable_accepts_a_real_database(tmp_path):
    import bootstrap
    path = tmp_path / "x.db"
    path.write_bytes(_built_db(tmp_path))
    assert bootstrap.servable(path) is True


@pytest.mark.parametrize("name,blob", [
    ("missing", None),
    ("empty", b""),
    ("a 404 page", b"<!DOCTYPE html><title>Not Found</title>"),
    ("a truncated transfer", b"SQLite format 3\x00" + b"\x00" * 40),
])
def test_servable_rejects_everything_else(tmp_path, name, blob):
    import bootstrap
    path = tmp_path / "x.db"
    if blob is not None:
        path.write_bytes(blob)
    assert bootstrap.servable(path) is False, name


def test_servable_rejects_a_database_with_no_curves(tmp_path):
    """Schema and no rows is what an interrupted first build leaves behind,
    and it would serve a site where every route returns an empty list."""
    import bootstrap
    path = tmp_path / "empty.db"
    db.connect(path).close()
    assert bootstrap.servable(path) is False


def test_download_unpacks_a_gzipped_artifact(tmp_path, monkeypatch):
    import bootstrap
    raw = _built_db(tmp_path)
    _serve(monkeypatch, gzip.compress(raw))
    dest = tmp_path / "out.db"
    assert bootstrap.download_prebuilt("https://example.com/db.gz", dest) is True
    assert dest.read_bytes() == raw


def test_download_accepts_an_uncompressed_artifact(tmp_path, monkeypatch):
    import bootstrap
    raw = _built_db(tmp_path)
    _serve(monkeypatch, raw)
    dest = tmp_path / "out.db"
    assert bootstrap.download_prebuilt("https://example.com/db", dest) is True
    assert dest.read_bytes() == raw


@pytest.mark.parametrize("name,payload", [
    ("a 404", urllib.error.HTTPError("u", 404, "Not Found", {}, None)),
    ("a dead host", urllib.error.URLError("no route to host")),
    ("a timeout", TimeoutError("timed out")),
    ("an HTML error page", b"<!DOCTYPE html><title>Not Found</title>"),
    ("half a file", gzip.compress(b"SQLite format 3\x00" + b"\x00" * 40)),
])
def test_a_bad_artifact_is_declined_and_leaves_nothing_behind(
        tmp_path, monkeypatch, name, payload):
    import bootstrap
    _serve(monkeypatch, payload)
    dest = tmp_path / "out.db"
    assert bootstrap.download_prebuilt("https://example.com/db.gz", dest) is False, name
    assert not dest.exists(), f"{name} left a stump where the database goes"
    assert list(tmp_path.glob("out.db.part*")) == [], f"{name} left a temp file"


def test_a_bad_artifact_does_not_overwrite_a_good_database(tmp_path, monkeypatch):
    """The download happens beside the real file and is moved in at the end,
    so a failure cannot take out a database that was already there."""
    import bootstrap
    raw = _built_db(tmp_path)
    dest = tmp_path / "out.db"
    dest.write_bytes(raw)
    _serve(monkeypatch, urllib.error.HTTPError("u", 500, "Server Error", {}, None))
    assert bootstrap.download_prebuilt("https://example.com/db.gz", dest) is False
    assert dest.read_bytes() == raw
    assert bootstrap.servable(dest) is True


def test_bootstrap_uses_the_artifact_and_then_needs_no_network(
        monkeypatch, tmp_path):
    """The whole point: a deploy that finds the asset does not go near HDX."""
    import bootstrap
    from ingest import seed as seed_mod
    dest = tmp_path / "test.db"
    monkeypatch.setattr(bootstrap.db, "DB_PATH", dest)
    monkeypatch.setattr(bootstrap, "artifact_url",
                        lambda: "https://example.com/db.gz")
    _serve(monkeypatch, gzip.compress(_built_db(tmp_path)))
    # The real artifact contains the seed, so reconciling the two finds
    # nothing. Stand in an empty seed rather than let the repository's own
    # 19,292 rows land in a database that has no prices to pair them with.
    empty_seed = tmp_path / "seed.csv.gz"
    seed_mod.export(db.connect(tmp_path / "donor.db"), empty_seed, verbose=False)
    monkeypatch.setattr(bootstrap.seed, "SEED_PATH", empty_seed)

    def explode(*a, **k):
        raise AssertionError("went to HDX despite having the artifact")

    monkeypatch.setattr(bootstrap.wfp, "resolve", explode)
    monkeypatch.setattr(bootstrap.wfp, "fetch", explode)
    monkeypatch.setattr(sys, "argv", ["bootstrap.py"])
    assert bootstrap.main() == 0
    assert bootstrap.servable(dest)


def test_bootstrap_rebuilds_from_the_seed_when_the_artifact_is_missing(
        monkeypatch, tmp_path):
    """Day one, before the Action has ever run. The site still has to come up."""
    import bootstrap
    dest = tmp_path / "test.db"
    monkeypatch.setattr(bootstrap.db, "DB_PATH", dest)
    monkeypatch.setattr(bootstrap, "artifact_url",
                        lambda: "https://example.com/db.gz")
    _serve(monkeypatch, urllib.error.HTTPError("u", 404, "Not Found", {}, None))

    rebuilt = {}
    monkeypatch.setattr(bootstrap.seed, "load",
                        lambda conn, *a, **k: rebuilt.setdefault("seed", True))
    monkeypatch.setattr(bootstrap.wfp, "resolve",
                        lambda: ("http://example.invalid/x.csv", "rel"))
    monkeypatch.setattr(bootstrap.wfp, "fetch",
                        lambda url: rebuilt.setdefault("prices", True) and iter(()))
    monkeypatch.setattr(bootstrap.lag, "build", lambda conn, **k: 0)
    monkeypatch.setattr(sys, "argv", ["bootstrap.py"])

    # No curves get built from the empty stand-ins, so it still exits 1 - but
    # what is being asserted is that it tried the seed route at all.
    assert bootstrap.main() == 1
    assert rebuilt == {"seed": True, "prices": True}


def test_a_seed_newer_than_the_artifact_still_reaches_the_site(
        monkeypatch, tmp_path):
    """The artifact is a cache; the committed seed is the record. A seed
    pushed since the last publish must not lose to the download - it would
    lose silently, and the site would come up missing coordinates that are
    sitting in the repository."""
    import bootstrap
    from ingest import seed as seed_mod

    dest = tmp_path / "test.db"
    monkeypatch.setattr(bootstrap.db, "DB_PATH", dest)
    monkeypatch.setattr(bootstrap, "artifact_url",
                        lambda: "https://example.com/db.gz")
    _serve(monkeypatch, gzip.compress(_built_db(tmp_path)))

    # a seed carrying a coordinate the artifact has never heard of
    seed_path = tmp_path / "seed.csv.gz"
    donor = db.connect(tmp_path / "donor.db")
    donor.execute("INSERT INTO weather VALUES (28.67,77.22,'2024-01',5.0,30.0,20.0)")
    donor.commit()
    seed_mod.export(donor, seed_path, verbose=False)
    monkeypatch.setattr(seed_mod, "SEED_PATH", seed_path)
    monkeypatch.setattr(bootstrap.seed, "SEED_PATH", seed_path)

    rebuilt = {}
    monkeypatch.setattr(bootstrap.lag, "build",
                        lambda conn, **k: rebuilt.setdefault("curves", True))
    monkeypatch.setattr(sys, "argv", ["bootstrap.py"])
    assert bootstrap.main() == 0

    after = db.connect(dest)
    rows = after.execute("SELECT COUNT(*) c FROM weather").fetchone()["c"]
    assert rows == 1, "the seed's row never made it into the downloaded database"
    assert rebuilt == {"curves": True}, "new weather arrived but the curves were not rebuilt"


def test_a_seed_the_artifact_already_contains_changes_nothing(
        monkeypatch, tmp_path):
    """The usual case, every night: do not rebuild 547 curves for nothing."""
    import bootstrap
    from ingest import seed as seed_mod

    dest = tmp_path / "test.db"
    monkeypatch.setattr(bootstrap.db, "DB_PATH", dest)
    monkeypatch.setattr(bootstrap, "artifact_url",
                        lambda: "https://example.com/db.gz")
    _serve(monkeypatch, gzip.compress(_built_db(tmp_path)))

    empty_seed = tmp_path / "seed.csv.gz"
    seed_mod.export(db.connect(tmp_path / "donor.db"), empty_seed, verbose=False)
    monkeypatch.setattr(bootstrap.seed, "SEED_PATH", empty_seed)

    def explode(*a, **k):
        raise AssertionError("rebuilt the curves when nothing new arrived")

    monkeypatch.setattr(bootstrap.lag, "build", explode)
    monkeypatch.setattr(sys, "argv", ["bootstrap.py"])
    assert bootstrap.main() == 0


def test_no_artifact_flag_skips_the_download(monkeypatch, tmp_path):
    import bootstrap
    monkeypatch.setattr(bootstrap.db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(bootstrap, "artifact_url",
                        lambda: (_ for _ in ()).throw(
                            AssertionError("asked for a URL despite --no-artifact")))
    monkeypatch.setattr(bootstrap.seed, "load", lambda *a, **k: 0)
    monkeypatch.setattr(bootstrap.wfp, "resolve",
                        lambda: ("http://example.invalid/x.csv", "rel"))
    monkeypatch.setattr(bootstrap.wfp, "fetch", lambda url: iter(()))
    monkeypatch.setattr(sys, "argv", ["bootstrap.py", "--no-artifact"])
    assert bootstrap.main() == 1


def test_the_publish_script_refuses_an_unservable_database(tmp_path):
    """The shell script and bootstrap.py check the same two things, so a
    database that could not be served never reaches the release in the first
    place. This pins the check they share."""
    import bootstrap
    empty = tmp_path / "empty.db"
    db.connect(empty).close()
    assert bootstrap.servable(empty) is False
    script = (ROOT / ".github" / "publish-db.sh").read_text()
    assert "quick_check" in script
    assert "refusing to publish" in script


def test_the_workflow_publishes_from_both_halves():
    """Prices and weather both leave a changed database behind, so both have
    to publish it. Easy to add to one and forget the other."""
    wf = (ROOT / ".github" / "workflows" / "refresh.yml").read_text()
    assert wf.count("publish-db.sh") == 2
    assert wf.count("ingest/seed.py load") == 2
    # Publishing has to come after the tests, or a broken run ships itself.
    for half in wf.split("  weather:"):
        if "publish-db.sh" in half:
            assert half.index("pytest") < half.index("publish-db.sh")


# --- what the page opens on ------------------------------------------------
# A visitor's whole impression is the first market the page picks for them, so
# that choice is part of the product and gets tested like one.

APP_JS = (ROOT / "web" / "js" / "app.js").read_text(encoding="utf-8")


_rank = lag.rank          # the rule itself lives in analysis/lag.py


def test_front_end_ranking_matches_the_python_one():
    """app.js carries a copy of lag.rank, because the page ranks client-side
    from data it already has. The copy is worth nothing if the original
    changes underneath it, so pin the three numbers that define the rule."""
    assert f"const MAX_LAG = {lag.MAX_LAG};" in APP_JS
    assert (f"{{ strong: {lag._TIER['strong'] // 10}, "
            f"weak: {lag._TIER['weak'] // 10} }}[c.confidence] || 0) * 10") in APP_JS
    assert (f"c.best_lag === 0 || c.best_lag === MAX_LAG ? "
            f"{lag.EDGE_PENALTY} : 0") in APP_JS


def test_the_share_card_quotes_the_curve_the_page_opens_on():
    """The card and the page must not disagree: a visitor who clicks a card
    about Ernakulam onions and lands on Kolkata tomatoes has been lied to."""
    import app as application
    assert application.lagmod.rank is lag.rank


def test_the_page_opens_on_evidence_not_on_the_biggest_r():
    """r = 0.62 on 32 months is a worse thing to lead with than r = 0.42 on
    118, and the confidence tier has to outweigh the correlation."""
    assert _rank("strong", 0.42, 4) > _rank("weak", 0.62, 4)
    assert _rank("weak", 0.30, 4) > _rank("noise", 0.95, 4)


def test_a_peak_at_the_edge_of_the_window_loses_to_an_interior_one():
    """Port Blair onions peak at lag 8, r = -0.43, on an island that ships its
    onions in. A maximum at the boundary of the search range is not
    demonstrably a maximum, so it does not get to be the first thing anyone
    sees. Ernakulam at lag 4, r = +0.42 over 118 months, does."""
    port_blair = _rank("strong", -0.432, 8)
    ernakulam = _rank("strong", 0.419, 4)
    assert ernakulam > port_blair
    assert _rank("strong", 0.419, 4) > _rank("strong", 0.419, 0)


def test_the_edge_penalty_cannot_demote_a_strong_curve_below_a_weak_one():
    """The penalty is a tie-breaker inside a tier, not a demotion. A strong
    curve at the boundary still beats a weak curve in the middle, because
    n = 105 months of history is worth more than a tidy-looking lag."""
    assert _rank("strong", 0.20, 8) > _rank("weak", 0.99, 4)


# --- keeping the README's numbers honest -----------------------------------
# Every figure in the README moves when the nightly backfill runs. Left to a
# human they would be wrong by the second night, so tools/coverage.py rewrites
# them from the database and the job commits the result.

def _readme_skeleton():
    """The marker pairs coverage.py fills, and nothing else."""
    return ("# Monsoon to Plate\n\n"
            "<!-- status:start -->\nold\n<!-- status:end -->\n"
            "<!-- seed:start -->\nold\n<!-- seed:end -->\n"
            "past the <!-- shipped:start -->0<!-- shipped:end --> coordinates\n"
            "<!-- tiers:start -->\nold\n<!-- tiers:end -->\n"
            "<!-- onions:start -->\nold\n<!-- onions:end -->\n"
            "<!-- signs:start -->\nold\n<!-- signs:end -->\n"
            "<!-- opens:start -->\nold\n<!-- opens:end -->\n"
            "Prose below that nothing may touch.\n")


def _coverage(conn, monkeypatch, tmp_path):
    import importlib
    cov = importlib.import_module("tools.coverage")
    monkeypatch.setattr(cov.db, "connect", lambda: conn)
    monkeypatch.setattr(cov, "SEED", tmp_path / "seed.csv.gz")
    (tmp_path / "seed.csv.gz").write_bytes(b"x" * 2000)
    return cov


def _flat(text):
    """Generated prose is hard-wrapped, so assert on the words, not the breaks."""
    return " ".join(text.split())


def test_coverage_fills_every_marker_from_the_database(conn, monkeypatch,
                                                        tmp_path):
    cov = _coverage(conn, monkeypatch, tmp_path)
    _market(conn, "Ernakulam", "Kerala", 9.98, 76.28, "Onions", best_r=0.419)
    out = cov.render(_readme_skeleton(), conn)
    assert "old" not in out
    assert "Prose below that nothing may touch." in out
    assert "| Coordinates cached | 1 of 1 " in out
    assert "Ernakulam" in out and "+0.419" in out
    assert "2 KB" in out                      # the stubbed seed, decimal KB


def test_coverage_is_idempotent(conn, monkeypatch, tmp_path):
    """Run twice in a row it must produce no diff, or the nightly job commits
    a no-op change to the README every single night."""
    cov = _coverage(conn, monkeypatch, tmp_path)
    _market(conn, "Ernakulam", "Kerala", 9.98, 76.28, "Onions")
    once = cov.render(_readme_skeleton(), conn)
    assert cov.render(once, conn) == once


def test_coverage_refuses_a_readme_with_no_markers(conn, monkeypatch, tmp_path):
    """Better a loud failure than a silently un-updated README."""
    cov = _coverage(conn, monkeypatch, tmp_path)
    with pytest.raises(LookupError):
        cov.render("# Monsoon to Plate\n", conn)


def test_the_onion_table_holds_the_positive_strong_curves_only(
        conn, monkeypatch, tmp_path):
    """The negative ones are the negative control and belong in their own
    sentence; mixed into the table they read as part of the finding."""
    cov = _coverage(conn, monkeypatch, tmp_path)
    _market(conn, "Ernakulam", "Kerala", 9.98, 76.28, "Onions", best_r=0.419)
    _market(conn, "Port Blair", "Andaman", 11.62, 92.73, "Onions",
            best_r=-0.432, best_lag=lag.MAX_LAG)
    out = cov.render(_readme_skeleton(), conn)
    table = out.split("| Market | Lag | r |")[1].split("\n\n")[0]
    assert "Ernakulam" in table and "Port Blair" not in table
    assert "runs the other way: **Port Blair**" in _flat(out)


def test_a_boundary_peak_is_called_out_as_one(conn, monkeypatch, tmp_path):
    cov = _coverage(conn, monkeypatch, tmp_path)
    _market(conn, "Port Blair", "Andaman", 11.62, 92.73, "Onions",
            best_r=-0.432, best_lag=lag.MAX_LAG)
    assert f"edge of the {lag.MAX_LAG}-month search window" in _flat(
        cov.render(_readme_skeleton(), conn))


def test_an_interior_negative_is_not_blamed_on_the_window(conn, monkeypatch,
                                                           tmp_path):
    """The boundary explanation is only true at the boundary."""
    cov = _coverage(conn, monkeypatch, tmp_path)
    _market(conn, "Somewhere", "Odisha", 20.2, 85.8, "Onions",
            best_r=-0.30, best_lag=3)
    assert "search window" not in cov.render(_readme_skeleton(), conn)


def test_the_committed_readme_has_the_markers_the_job_needs():
    """coverage.py raises if they are gone, which would break the nightly job
    at the last step - after it had already spent the rate limit."""
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    for name in ("status", "seed", "shipped", "tiers", "onions", "opens"):
        assert f"<!-- {name}:start -->" in text
        assert f"<!-- {name}:end -->" in text


# --- the share card ---------------------------------------------------------
# The card is the whole first impression on LinkedIn, and the backfill moves
# the curve it quotes every night, so it is generated per request from the
# same ranking the page uses.

def test_the_card_names_the_curve_the_page_will_open_on(conn, monkeypatch,
                                                         tmp_path):
    import app as application
    _market(conn, "Ernakulam", "Kerala", 9.98, 76.28, "Onions", best_r=0.419)
    _market(conn, "Kolkata", "West Bengal", 22.57, 88.37, "Tomatoes",
            best_r=-0.611, best_lag=7)
    assert application.headline_curve(conn)["market"] == "Kolkata"
    title, desc = application.card_text(conn)
    assert "Kolkata's tomatoes fall 7 months later" in title
    assert "Ernakulam" not in title


def test_the_card_says_rise_for_a_positive_curve(conn):
    import app as application
    _market(conn, "Ernakulam", "Kerala", 9.98, 76.28, "Onions", best_r=0.419)
    title, _ = application.card_text(conn)
    assert "onions rise 3 months later" in title


def test_the_card_reads_right_at_lag_zero_and_one(conn):
    import app as application
    _market(conn, "Dindigul", "Tamil Nadu", 10.36, 77.98, "Onions", best_lag=1)
    assert "1 month later" in application.card_text(conn)[0]
    conn.execute("UPDATE lags SET best_lag = 0")
    assert "the same month" in application.card_text(conn)[0]


def test_a_commodity_name_is_plural_or_it_is_not():
    """"Onions rise", but "wheat rises". The head noun is whatever is in front
    of the bracket, so the two Lentils entries are plural and the two Oil ones
    are not."""
    import app as application
    for name in ("Onions", "Tomatoes", "Potatoes", "Lentils (moong)", "Chickpeas"):
        assert application.is_plural(name), name
    for name in ("Wheat", "Wheat flour", "Rice", "Milk (pasteurized)",
                 "Sugar (jaggery/gur)", "Oil (groundnut)", "Ghee (vanaspati)",
                 "Salt (iodised)", "Tea (black)"):
        assert not application.is_plural(name), name


def test_the_card_says_rises_for_a_mass_noun(conn):
    """The title is the first thing anyone reads of this project, and
    "Jaipur's wheat rise" reads as a typo in a shop window."""
    import app as application
    _market(conn, "Jaipur", "Rajasthan", 26.91, 75.79, "Wheat",
            best_r=0.22, best_lag=5)
    title, _ = application.card_text(conn)
    assert "Jaipur's wheat rises 5 months later" in title


def test_the_front_end_pluralises_the_same_way():
    """The page writes its own headline in the browser and app.py writes the
    card on the server. Two copies of one rule, so pin them together."""
    assert 'split("(")[0].trim().toLowerCase().endsWith("s")' in APP_JS
    assert '`${subject} cost${plural ? "" : "s"} ' in APP_JS
    assert '`${subject} ${plural ? "do" : "does"} not follow it.`' in APP_JS


def test_the_card_ignores_noise(conn):
    """A noise curve is explicitly the thing the UI must not claim."""
    import app as application
    _market(conn, "Nowhere", "Nowhere", 1.0, 1.0, "Rice", best_r=0.9)
    conn.execute("UPDATE lags SET confidence = 'noise'")
    assert application.headline_curve(conn) is None
    assert application.card_text(conn) is None


def test_an_empty_database_leaves_the_files_own_card_alone(monkeypatch,
                                                            tmp_path):
    """A half-built deploy should serve a dull card, not a broken page."""
    body = _client(monkeypatch, tmp_path).get("/").get_data(as_text=True)
    assert 'property="og:title"' in body and "og:description" in body


def test_a_market_name_cannot_write_markup_into_the_card(conn, monkeypatch,
                                                          tmp_path):
    """Market and commodity names come out of a third-party CSV, and this is
    the one place they are interpolated into HTML rather than into a DOM
    node."""
    import app as application
    _market(conn, '"><script>x</script>', "Kerala", 9.98, 76.28, "Onions")
    title, _ = application.card_text(conn)
    page = application._meta('<meta property="og:title" content="old">',
                             "og:title", title)
    assert "<script>" not in page
    assert "&lt;script&gt;" in page


def test_the_served_page_carries_the_generated_card(conn, monkeypatch,
                                                     tmp_path):
    """End to end through the route, not just the helper."""
    import app as application
    monkeypatch.setattr(application.db, "DB_PATH", tmp_path / "test.db")
    _market(conn, "Bhopal", "Madhya Pradesh", 23.27, 77.4, "Onions",
            best_r=0.454, best_lag=3)
    monkeypatch.setattr(application, "_conn", lambda: conn)
    body = application.app.test_client().get("/").get_data(as_text=True)
    assert "Bhopal's onions rise 3 months later" in body
    # The description tags must carry this database's numbers, not the ones
    # typed into the file. (The lede keeps its figure as a no-JS fallback.)
    for tag in ('<meta property="og:description" content="',
                '<meta name="description" content="'):
        content = body.split(tag)[1].split('"')[0]
        assert "216,151" not in content
        assert "Bhopal onions" in content


def test_a_quote_in_a_name_cannot_break_out_of_the_attribute(conn):
    import app as application
    page = application._meta('<meta property="og:title" content="old">',
                             "og:title", 'He said "hi" & left')
    assert 'content="He said &quot;hi&quot; &amp; left">' in page


def test_the_files_own_card_names_no_market():
    """The tags in index.html are the fallback for a database with no curves.
    A market name baked in there is a claim that goes stale the night a
    stronger curve lands, and the file is also what a `git clone` reader
    sees."""
    head = (ROOT / "web" / "index.html").read_text(encoding="utf-8").split("</head>")[0]
    for name in ("Ernakulam", "Kolkata", "Bhopal", "Port Blair"):
        assert name not in head


def test_the_hero_in_the_file_names_no_market_either():
    """app.js replaces it on load, but a scraper and a no-JS visitor read the
    file."""
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    hero = html.split('id="hero"')[1].split("</h1>")[0]
    assert "Ernakulam" not in hero and "onions" not in hero
