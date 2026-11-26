"""Build a servable database from an empty checkout. Run it at deploy time.

The database is about 70 MB and is not in git, so a fresh Render build starts
with nothing. There are two ways to end up with one, and this tries them in
order:

  1. Download the artifact the nightly Action publishes - 11 MB gzipped, two
     or three seconds, and it already contains every coordinate backfilled so
     far. No key, no secret: it is a release asset on a public repository.

  2. Reassemble it, from the two things that are portable on their own:

         data/weather-seed.csv.gz   the rate-limited part, checked in  (instant)
         WFP via HDX                one free download, any IP          (~20 s)

     and recompute the lag curves from those.

The second path is not a fallback in the apologetic sense - it is the one that
runs on day one, before any Action has had a chance to publish anything, and it
produces a complete site on its own. The artifact is a cache in front of it.
**The committed seed, not the artifact, is the record**: an artifact that is
missing, truncated, corrupt or serving a 404 page costs one wasted second and
then this rebuilds from the seed instead.

Re-running is cheap: a database that already has curves in it is left alone, so
a redeploy that changed only the CSS does neither of the above.

    python bootstrap.py              build if needed
    python bootstrap.py --refresh    rebuild even if data is already present
    python bootstrap.py --no-artifact   skip step 1 and rebuild from the seed

Where the artifact lives is worked out from the repository this checkout came
from, so a fork needs no configuration. MONSOON_DB_URL overrides the whole
calculation with a URL of your own.
"""
import gzip
import os
import shutil
import sqlite3
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).parent
sys.path.insert(0, str(ROOT))

import db                                    # noqa: E402
from analysis import lag                     # noqa: E402
from ingest import seed, wfp                 # noqa: E402

# The nightly job uploads to one rolling release rather than tagging a new one
# every night, so the URL never changes and the repository does not accumulate
# a release per day.
ARTIFACT_TAG = "db-latest"
ARTIFACT_NAME = "monsoon.db.gz"
ARTIFACT_TIMEOUT = 300           # seconds; 11 MB, but a free runner is slow
GZIP_MAGIC = b"\x1f\x8b"


def counts(conn):
    return {t: conn.execute(f"SELECT COUNT(*) c FROM {t}").fetchone()["c"]
            for t in ("prices", "weather", "lags")}


def repo_slug():
    """'owner/repo' for the repository this checkout came from, or None.

    Checked in order of how explicit they are. The last one is what makes this
    work anywhere: Render clones the repository, so the remote is right there
    even when none of the platform variables are.
    """
    for var in ("MONSOON_DB_REPO", "RENDER_GIT_REPO_SLUG", "GITHUB_REPOSITORY"):
        value = (os.environ.get(var) or "").strip().strip("/")
        if value.count("/") == 1:
            return value
    try:
        remote = subprocess.run(
            ["git", "config", "--get", "remote.origin.url"],
            cwd=ROOT, capture_output=True, text=True, timeout=10,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    if not remote:
        return None
    # https://github.com/owner/repo.git  |  git@github.com:owner/repo.git
    tail = remote.rsplit("github.com", 1)[-1].lstrip(":/")
    if tail.endswith(".git"):
        tail = tail[:-4]
    return tail.strip("/") if tail.count("/") == 1 else None


def artifact_url():
    """Where the prebuilt database should be, or None if we cannot tell."""
    explicit = (os.environ.get("MONSOON_DB_URL") or "").strip()
    if explicit:
        return explicit
    slug = repo_slug()
    if not slug:
        return None
    return (f"https://github.com/{slug}/releases/download/"
            f"{ARTIFACT_TAG}/{ARTIFACT_NAME}")


def servable(path):
    """Does this file hold a database that could actually answer a request?

    Checked before trusting a download and before deciding a build has nothing
    to do. An interrupted transfer, a 404 page saved to disk and a database
    full of schema but no rows all fail here, and all three otherwise end up
    as a live site that answers every route with an empty list.
    """
    path = Path(path)
    if not path.exists() or path.stat().st_size == 0:
        return False
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                return False
            return conn.execute("SELECT COUNT(*) FROM lags").fetchone()[0] > 0
        finally:
            conn.close()
    except sqlite3.Error:
        return False


def download_prebuilt(url, path, timeout=ARTIFACT_TIMEOUT):
    """Fetch the prebuilt database. True only if the result is usable.

    Everything is done beside the real path and moved into place at the end,
    so a failure half way through cannot leave a stump where the database goes.
    Any error at all is caught: this step is an optimisation, and no way for it
    to fail is worth failing a deploy over when rebuilding from the seed is
    sitting right there.
    """
    print(f"prebuilt database: {url}")
    path.parent.mkdir(parents=True, exist_ok=True)
    # Named off the real file so .gitignore's data/*.db covers them too.
    part = path.with_name(path.name + ".part")
    plain = path.with_name(path.name + ".part.unpacked")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "monsoon-to-plate"})
        with urllib.request.urlopen(req, timeout=timeout) as r:   # noqa: S310
            with open(part, "wb") as fh:
                shutil.copyfileobj(r, fh)
        got = part.stat().st_size
        print(f"  fetched {got / 1e6:.1f} MB")

        with open(part, "rb") as fh:
            packed = fh.read(2) == GZIP_MAGIC
        if packed:
            with gzip.open(part, "rb") as src, open(plain, "wb") as dst:
                shutil.copyfileobj(src, dst)
            part.unlink()
            plain.replace(part)
            print(f"  unpacked to {part.stat().st_size / 1e6:.1f} MB")

        if not servable(part):
            print("  not a usable database - rebuilding from the seed instead")
            return False
        part.replace(path)
        print("  using it")
        return True
    except Exception as err:                   # noqa: BLE001 - see the docstring
        print(f"  unavailable ({type(err).__name__}: {err}) - "
              f"rebuilding from the seed instead")
        return False
    finally:
        for leftover in (part, plain):
            try:
                leftover.unlink(missing_ok=True)
            except OSError:
                pass


def main():
    refresh = "--refresh" in sys.argv
    no_artifact = "--no-artifact" in sys.argv

    # Only when there is nothing to serve. `servable` rather than `exists`,
    # because a stray connection creates an empty file and an empty file is
    # not a reason to skip the download.
    used_artifact = False
    if (refresh or not servable(db.DB_PATH)) and not no_artifact:
        url = artifact_url()
        if url:
            used_artifact = download_prebuilt(url, db.DB_PATH)
        else:
            print("no artifact URL could be worked out; building from the seed")

    conn = db.connect()
    have = counts(conn)
    print(f"start: {have['prices']:,} prices, {have['weather']:,} weather, "
          f"{have['lags']:,} curves")

    if used_artifact:
        # The artifact is a cache and data/weather-seed.csv.gz is the record,
        # so the record gets the last word. A seed pushed since the last
        # publish would otherwise lose to the download, and lose silently: the
        # site would come up fine, just missing the coordinates somebody had
        # gone to the trouble of committing. INSERT OR IGNORE, so a seed that
        # is behind cannot undo a download that is ahead - this can only add.
        # Two tenths of a second when the two agree, which is almost always.
        before = conn.execute("SELECT COUNT(*) c FROM weather").fetchone()["c"]
        # Passed rather than left to the default, which binds at import time
        # and so cannot be pointed anywhere else by a test.
        seed.load(conn, seed.SEED_PATH, verbose=False)
        gained = conn.execute(
            "SELECT COUNT(*) c FROM weather").fetchone()["c"] - before
        if gained:
            print(f"the committed seed holds {gained:,} rows the artifact did "
                  f"not; rebuilding the curves over both")
            lag.build(conn, verbose=False)
            have = counts(conn)
            print(f"now:   {have['prices']:,} prices, {have['weather']:,} "
                  f"weather, {have['lags']:,} curves")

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
