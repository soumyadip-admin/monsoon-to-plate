"""Build a servable database from an empty checkout. Run it at deploy time.

The database is about 70 MB and is not in git, so a fresh Render build starts with
nothing. This reassembles it from the two things that *are* portable:

    data/weather-seed.csv.gz   the rate-limited part, checked in     (instant)
    WFP via HDX                one free download, works from any IP  (~25 s)

and then recomputes the lag curves from those. Total about a minute, no API
key, no secret, nothing to copy by hand.

Re-running is cheap: a database that already has curves in it is left alone,
so a redeploy that changed only the CSS does not re-download anything.

    python bootstrap.py              build if needed
    python bootstrap.py --refresh    rebuild even if data is already present

If you would rather ship a prebuilt file, set MONSOON_DB_URL to something
curl can reach and that is used instead.
"""
import os
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).parent
sys.path.insert(0, str(ROOT))

import db                                    # noqa: E402
from analysis import lag                     # noqa: E402
from ingest import seed, wfp                 # noqa: E402


def counts(conn):
    return {t: conn.execute(f"SELECT COUNT(*) c FROM {t}").fetchone()["c"]
            for t in ("prices", "weather", "lags")}


def download_prebuilt(url, path):
    print(f"MONSOON_DB_URL is set, fetching {url}")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    urllib.request.urlretrieve(url, tmp)       # noqa: S310 - operator-supplied
    tmp.replace(path)
    print(f"downloaded {path.stat().st_size / 1e6:.1f} MB")


def main():
    refresh = "--refresh" in sys.argv

    url = os.environ.get("MONSOON_DB_URL")
    if url and (refresh or not db.DB_PATH.exists()):
        download_prebuilt(url, db.DB_PATH)

    conn = db.connect()
    have = counts(conn)
    print(f"start: {have['prices']:,} prices, {have['weather']:,} weather, "
          f"{have['lags']:,} curves")

    if have["lags"] and not refresh:
        print("already servable, nothing to do")
        return 0

    # Weather first: it is instant, and it is the half that cannot be refetched
    # on demand. Prices are the slow half but they are always available.
    if not have["weather"] or refresh:
        seed.load(conn)

    if not have["prices"] or refresh:
        release_url, modified = wfp.resolve()
        print(f"fetching prices: {release_url}")
        n = wfp.load(conn, wfp.fetch(release_url))
        db.set_meta(conn, "wfp_last_modified", modified)
        conn.commit()
        print(f"loaded {n:,} price rows (WFP release {modified})")

    built = lag.build(conn, verbose=False)
    print(f"built {built} lag curves")

    final = counts(conn)
    print(f"done:  {final['prices']:,} prices, {final['weather']:,} weather, "
          f"{final['lags']:,} curves")

    if not final["lags"]:
        # Better a failed build than a deploy that answers every route with an
        # empty list. Render will show this log and keep the previous release.
        print("ERROR: no lag curves were built, so there is nothing to serve.",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
