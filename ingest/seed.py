"""Carry the weather cache in the repository instead of in a 70 MB database.

Of the three tables, only `weather` is expensive. Prices are one free 25 MB
download that works from any IP, and the lag curves are a few seconds of
arithmetic. The weather is the part that costs a night of rate-limited
Open-Meteo calls per handful of coordinates - so that, and only that, is
checked in.

At roughly 30 bytes a month-row gzipped, a coordinate's whole 62-year history
costs about 7 KB. All 168 of them would still be comfortably under 2 MB,
which is a sane thing to keep in git and a very sane thing for a deploy to
read.

The nightly job rewrites this file after each backfill, so coverage grows in
the repository where a deploy can actually see it, rather than inside a CI
cache that only CI can read.
"""
import csv
import gzip
import io
import sys
from pathlib import Path

SEED_PATH = Path(__file__).parent.parent / "data" / "weather-seed.csv.gz"
HEADER = ["latitude", "longitude", "month", "rain_mm", "tmax_c", "tmin_c"]


def _cell(v, places):
    # Empty rather than "None": a month with no reading is genuinely unknown,
    # and the loader has to put NULL back, not 0.0.
    if v is None:
        return ""
    r = round(v, places)
    if r == 0:
        # Collapse negative zero. A Himalayan December has tmin around -0.04,
        # which rounds to -0.0, and "%g" writes that as "-0". SQLite hands it
        # back as plain 0.0, so exporting a file and then exporting the
        # database you loaded it into produced two different files - and the
        # nightly job would commit that one character every time the Actions
        # cache was evicted. Found by doing exactly that.
        r = 0.0
    return f"{r:g}"


def export(conn, path=SEED_PATH, verbose=True):
    """Write every cached weather row, sorted, to a gzipped CSV."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = conn.execute(
        "SELECT latitude, longitude, month, rain_mm, tmax_c, tmin_c FROM weather "
        "ORDER BY latitude, longitude, month").fetchall()
    # mtime=0 and an empty filename keep an unchanged export byte-identical.
    # Left to itself gzip stamps both the clock and the output path into its
    # header, so every nightly run would look like a change to git even when
    # no new weather arrived - and the committed file would carry whichever
    # machine happened to build it.
    with open(path, "wb") as raw, \
            gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as gz, \
            io.TextIOWrapper(gz, encoding="utf-8", newline="") as fh:
        out = csv.writer(fh)
        out.writerow(HEADER)
        for r in rows:
            out.writerow([
                _cell(r["latitude"], 2), _cell(r["longitude"], 2), r["month"],
                _cell(r["rain_mm"], 1), _cell(r["tmax_c"], 1), _cell(r["tmin_c"], 1),
            ])
    if verbose:
        coords = len({(r["latitude"], r["longitude"]) for r in rows})
        print(f"wrote {len(rows):,} month-rows for {coords} coordinates to "
              f"{path.name} ({path.stat().st_size / 1000:.0f} KB)")
    return len(rows)


def load(conn, path=SEED_PATH, verbose=True):
    """Read the seed back into the weather table. Safe to re-run."""
    path = Path(path)
    if not path.exists():
        if verbose:
            print(f"no seed at {path} - nothing to load")
        return 0
    rows = []
    with gzip.open(path, "rt", encoding="utf-8", newline="") as fh:
        for r in csv.DictReader(fh):
            rows.append((
                float(r["latitude"]), float(r["longitude"]), r["month"],
                float(r["rain_mm"]) if r["rain_mm"] else None,
                float(r["tmax_c"]) if r["tmax_c"] else None,
                float(r["tmin_c"]) if r["tmin_c"] else None,
            ))
    # INSERT OR IGNORE, not REPLACE: a live database may hold months the seed
    # predates, and a stale checked-in file must never overwrite fresher data.
    conn.executemany("INSERT OR IGNORE INTO weather VALUES (?,?,?,?,?,?)", rows)
    conn.commit()
    if verbose:
        print(f"loaded {len(rows):,} month-rows from {path.name}")
    return len(rows)


def main():
    sys.path.insert(0, str(Path(__file__).parent.parent))
    import db

    conn = db.connect()
    if len(sys.argv) > 1 and sys.argv[1] == "load":
        load(conn)
    else:
        export(conn)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
