"""Preserve the Water Quality Portal (WQX 2.2 profiles) as ZIPs of results by state and date window.

    python -m datasites_core.wqp --dest D:/datasites-archive --states 10 44
    python -m datasites_core.wqp --dest D:/datasites-archive --stations      # monitoring locations, by state

One request at a time, with a pause. The portal sends its result count with each answer, so a ZIP is kept only if its CRC is right
and it has exactly that many rows. Windows above SPLIT results are halved. Undated results fall in no window: each state's
ledger compares the windows' sum with the state's total and records the difference. Reruns skip windows already held, except
the newest ones (--refresh-days).

Not covered: USGS results after 2024-03-11, which are only in the WQX 3.0 service, and that sends no counts to check against.
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import sys
import time
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

import httpx

from .acquire import CHUNK, USER_AGENT, Refused, _append, _request, read_ledger

BASE = "https://www.waterqualitydata.us/data"
SPLIT = 400_000
FIRST = date(1800, 1, 1)
MAX_TRIES = 4

# the portal's US state codes: FIPS states, DC and the territories it lists
STATES = [f"{n:02d}" for n in range(1, 57) if n not in (3, 7, 14, 43, 52)] + ["60", "66", "69", "72", "78"]


def windows(today: date) -> Iterator[tuple[date, date]]:
    """Wide early windows, then one a year; big ones are split when their count comes back."""
    yield FIRST, date(1949, 12, 31)
    for start in range(1950, 1970, 5):
        yield date(start, 1, 1), date(start + 4, 12, 31)
    for year in range(1970, today.year + 1):
        yield date(year, 1, 1), min(date(year, 12, 31), today)


def halves(lo: date, hi: date) -> list[tuple[date, date]]:
    mid = lo + (hi - lo) // 2
    return [(lo, mid), (mid + timedelta(days=1), hi)]


def result_url(state: str, lo: date, hi: date) -> str:
    return (
        f"{BASE}/Result/search?statecode=US:{state}&startDateLo={lo:%m-%d-%Y}&startDateHi={hi:%m-%d-%Y}"
        "&mimeType=csv&zip=yes&dataProfile=resultPhysChem"
    )


def count_rows(path: Path) -> int:
    """Rows in the ZIP's one CSV, counted by record, after its CRC has been checked by reading it through."""
    import csv
    import io

    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        if len(names) != 1:
            raise ValueError(f"expected one file in the ZIP, found {len(names)}")
        with z.open(names[0]) as raw:
            return max(sum(1 for _ in csv.reader(io.TextIOWrapper(raw, encoding="utf-8", newline=""))) - 1, 0)


def count(client: httpx.Client, url: str) -> int:
    res = client.head(url)
    res.raise_for_status()
    return int(res.headers.get("total-result-count", 0))


def fetch_window(client, folder: Path, state: str, lo: date, hi: date, *, sleep=time.sleep) -> dict[str, Any] | None:
    """One window's ledger row, or None if it must be split."""
    url = result_url(state, lo, hi)
    part = folder / "partial" / f"{state}-{lo:%Y%m%d}-{hi:%Y%m%d}.part"
    part.parent.mkdir(parents=True, exist_ok=True)
    problem = "no attempt"
    for attempt in range(MAX_TRIES):
        res = _request(client, url, sleep=sleep)
        try:
            res.raise_for_status()
            if "total-result-count" not in res.headers:
                raise ValueError("the answer has no result count")
            expected = int(res.headers["total-result-count"])
            if expected > SPLIT and hi > lo:
                return None
            if expected:
                with part.open("wb") as fh:
                    for chunk in res.iter_bytes():
                        fh.write(chunk)
                rows = count_rows(part)
                if rows != expected:
                    raise ValueError(f"{rows} rows, the portal said {expected}")
        except (httpx.TransportError, zipfile.BadZipFile, EOFError, ValueError) as err:
            problem = f"{type(err).__name__}: {err}"
            part.unlink(missing_ok=True)
            sleep(30 * (attempt + 1))
            continue
        finally:
            res.close()
        row = {"state": state, "from": lo.isoformat(), "to": hi.isoformat(), "url": url, "rows": expected, "sha256": None, "bytes": 0}
        row["retrieved_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        if expected:
            sha = hashlib.sha256()
            with part.open("rb") as fh:
                while block := fh.read(CHUNK):
                    sha.update(block)
            row["sha256"], row["bytes"] = sha.hexdigest(), part.stat().st_size
            row["name"] = f"wqp-{state}-{lo:%Y%m%d}-{hi:%Y%m%d}.zip"
            final = folder / "files" / row["sha256"] / row["name"]
            final.parent.mkdir(parents=True, exist_ok=True)
            part.replace(final)
        return row
    raise ValueError(problem)


def run_state(client, folder: Path, state: str, today: date, *, refresh_days: int, min_free_gb: float, pause: float, sleep=time.sleep) -> bool:
    folder.mkdir(parents=True, exist_ok=True)
    held: dict[tuple[str, str], dict[str, Any]] = {}
    for row in read_ledger(folder):
        if row.get("state") == state and "rows" in row:
            held[row["from"], row["to"]] = row
    stale = (today - timedelta(days=refresh_days)).isoformat()
    todo, ok, got = list(windows(today))[::-1], True, 0
    while todo:
        lo, hi = todo.pop()
        key = (lo.isoformat(), hi.isoformat())
        if key in held and key[1] < stale:
            got += held[key]["rows"]
            continue
        if any(a >= key[0] and b <= key[1] and (a, b) != key for a, b in held) and hi > lo:
            todo += halves(lo, hi)[::-1]  # split on an earlier run
            continue
        if shutil.disk_usage(folder).free < min_free_gb * 1e9:
            raise RuntimeError(f"less than {min_free_gb:g} GB free; stopping")
        try:
            row = fetch_window(client, folder, state, lo, hi, sleep=sleep)
        except (httpx.HTTPError, ValueError) as err:
            ok = False
            stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            _append(folder / "failures.jsonl", {"state": state, "from": key[0], "to": key[1], "at": stamp, "reason": f"{type(err).__name__}: {err}"})
            print(f"{state} {key[0]}..{key[1]} failed: {err}", flush=True)
            continue
        finally:
            sleep(pause)
        if row is None:
            todo += halves(lo, hi)[::-1]
            continue
        _append(folder / "ledger.jsonl", row)
        got += row["rows"]
        print(f"{state} {key[0]}..{key[1]} {row['rows']} rows {row['bytes']} bytes", flush=True)
    total = count(client, f"{BASE}/Result/search?statecode=US:{state}&mimeType=csv")
    _append(folder / "totals.jsonl", {"state": state, "on": today.isoformat(), "portal_total": total, "in_windows": got, "difference": total - got, "complete": ok})
    print(f"{state}: {got} of {total} results ({total - got} in no window: undated, future-dated or failed)", flush=True)
    return ok


def station_url(state: str) -> str:
    return f"{BASE}/Station/search?statecode=US:{state}&mimeType=csv&zip=yes"


def fetch_stations(client, folder: Path, state: str, *, sleep=time.sleep) -> dict[str, Any]:
    """One state's monitoring locations (coordinates, type, county, HUC), kept only if the ZIP has exactly the
    Total-Site-Count rows the portal announced. Today's list, not a history: a rerun fetches it again."""
    url = station_url(state)
    part = folder / "partial" / f"stations-{state}.part"
    part.parent.mkdir(parents=True, exist_ok=True)
    problem = "no attempt"
    for attempt in range(MAX_TRIES):
        res = _request(client, url, sleep=sleep)
        try:
            res.raise_for_status()
            if "total-site-count" not in res.headers:
                raise ValueError("the answer has no site count")
            expected = int(res.headers["total-site-count"])
            with part.open("wb") as fh:
                for chunk in res.iter_bytes():
                    fh.write(chunk)
            rows = count_rows(part)
            if rows != expected:
                raise ValueError(f"{rows} rows, the portal said {expected}")
        except (httpx.TransportError, zipfile.BadZipFile, EOFError, ValueError) as err:
            problem = f"{type(err).__name__}: {err}"
            part.unlink(missing_ok=True)
            sleep(30 * (attempt + 1))
            continue
        finally:
            res.close()
        sha = hashlib.sha256()
        with part.open("rb") as fh:
            while block := fh.read(CHUNK):
                sha.update(block)
        row = {"state": state, "url": url, "rows": expected, "sha256": sha.hexdigest(), "bytes": part.stat().st_size}
        row["retrieved_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        row["name"] = f"wqp-stations-{state}.zip"
        final = folder / "files" / row["sha256"] / row["name"]
        final.parent.mkdir(parents=True, exist_ok=True)
        part.replace(final)
        return row
    raise ValueError(problem)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dest", type=Path, required=True)
    parser.add_argument("--states", nargs="+", default=STATES, choices=STATES)
    parser.add_argument("--refresh-days", type=int, default=0, help="fetch again the windows that end this recently")
    parser.add_argument("--min-free-gb", type=float, default=50)
    parser.add_argument("--pause", type=float, default=3)
    parser.add_argument("--stations", action="store_true", help="fetch each state's monitoring locations into wqp-stations/")
    args = parser.parse_args(argv)
    ok, today = True, datetime.now(timezone.utc).date()
    with httpx.Client(headers={"User-Agent": USER_AGENT}, follow_redirects=True, timeout=httpx.Timeout(600, connect=15)) as client:
        for state in args.states:
            try:
                if args.stations:
                    folder = args.dest / "wqp-stations"
                    row = fetch_stations(client, folder, state)
                    _append(folder / "ledger.jsonl", row)
                    print(f"{state}: {row['rows']} stations, {row['bytes']} bytes", flush=True)
                    time.sleep(args.pause)
                    continue
                ok = run_state(client, args.dest / "wqp", state, today, refresh_days=args.refresh_days, min_free_gb=args.min_free_gb, pause=args.pause) and ok
            except Refused as err:
                print(f"the portal refused a request, stopping: {err}", file=sys.stderr, flush=True)
                return 1
            except (httpx.HTTPError, ValueError) as err:
                ok = False
                print(f"{state}: {type(err).__name__}: {err}", file=sys.stderr, flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
