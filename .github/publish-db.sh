#!/usr/bin/env bash
#
# Publish data/monsoon.db as a release asset, which is what a Render build
# downloads instead of reassembling one. Called by both halves of refresh.yml.
#
# One rolling tag rather than a release a night. The URL bootstrap.py works out
# has to stay the same from one deploy to the next, and a repository carrying
# four hundred releases reads as a mistake rather than as a pipeline.
# `--clobber` replaces the asset on the existing tag.
#
# Run unconditionally once the tests have passed, including on a night that
# changed nothing. An upload nobody needed costs eleven megabytes of a free
# allowance; an asset that quietly stopped being refreshed costs every deploy
# after it serving month-old prices, and that is the kind of thing nobody
# notices for weeks.
#
# Nothing here is secret. GITHUB_TOKEN is issued to the run, the repository is
# public, and the data inside the file is published under the licences named
# in the release notes below.
set -euo pipefail

TAG=db-latest
FILE=monsoon.db.gz
DB=data/monsoon.db

if [ ! -f "$DB" ]; then
  echo "no $DB to publish" >&2
  exit 1
fi

# Refuse to publish something a deploy could not serve. bootstrap.py checks the
# same two things after downloading, but finding out here means the broken file
# never reaches the release in the first place.
#
# VACUUM first. This database lives for months in an Actions cache, having its
# lag table emptied and rebuilt every night, so it accumulates free pages that
# nobody downloading it needs: half a second of work took a real one from
# 74.8 MB to 67.5 MB, and the asset from 11.9 MB to 10.0 MB.
python - <<'PY'
import sqlite3
conn = sqlite3.connect("data/monsoon.db")
conn.execute("VACUUM")
if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
    raise SystemExit("database fails its integrity check - not publishing")
rows = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        for t in ("prices", "weather", "lags")}
print(f"publishing {rows['prices']:,} prices, {rows['weather']:,} weather, "
      f"{rows['lags']:,} curves")
if not rows["lags"]:
    raise SystemExit("no lag curves - refusing to publish an unservable database")
PY

gzip -9 -c "$DB" > "$FILE"
echo "$(du -h "$DB" | cut -f1) database -> $(du -h "$FILE" | cut -f1) asset"

if ! gh release view "$TAG" >/dev/null 2>&1; then
  gh release create "$TAG" \
    --title "Prebuilt database (rolling)" \
    --notes-file - <<'NOTES'
`monsoon.db.gz` is the SQLite database the site serves, rebuilt and replaced in
place by the scheduled job in `.github/workflows/refresh.yml`. The tag is
reused, so this URL is stable:

    https://github.com/OWNER/REPO/releases/download/db-latest/monsoon.db.gz

`bootstrap.py` downloads it at deploy time rather than reassembling the
database from scratch, and works out the address from the repository it was
cloned from, so a fork needs no configuration. If the asset is missing,
truncated or corrupt the build rebuilds from `data/weather-seed.csv.gz` plus
one price download instead — this file is a cache, the committed seed is the
record.

**Attribution, which travels with the data:**

- Food prices: WFP via HDX, CC BY-IGO. Originally the Department of Consumer
  Affairs, Government of India, via FAO GIEWS.
- Weather: "Weather data by Open-Meteo.com", CC BY 4.0, ERA5 reanalysis.
  Open-Meteo's free tier is non-commercial.
NOTES
  echo "created release $TAG"
fi

gh release upload "$TAG" "$FILE" --clobber
echo "published $TAG/$FILE"
