"""The permanent archive of original files: archive/<dataset>/ in the bucket, beside the published data.

    python -m datasites_core.archive verify --src D:/datasites-archive svi eji
    python -m datasites_core.archive push   --src D:/datasites-archive --target staging svi
    python -m datasites_core.archive fetch  --target production echo

verify  reads every file the local ledger lists and checks its size, SHA-256 and, for ZIPs, every member's CRC
push    copies files an earlier run of acquire.py or wqp.py left on this disk into the archive
fetch   acquires from the sources straight into the archive, one file on disk at a time

Layout: archive/<dataset>/files/<sha256>/<name> and archive/<dataset>/ledger.jsonl (acquire.py's rows, oldest first).
Files are written before the ledger rows that name them, so a row always has its file. Keys hold the content's hash, so a
version is never overwritten; the stores refuse to delete archive/ keys, and retention.py only collects blobs/ and raw/.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import mimetypes
import shutil
import sys
import tempfile
import time
import zipfile
import zlib
from pathlib import Path
from typing import Any

import httpx

from . import acquire as acq
from .store import ARCHIVE_PREFIX, TARGETS, PreconditionFailed, Store, open_store

Row = dict[str, Any]


def file_key(dataset: str, row: Row) -> str:
    return f"{ARCHIVE_PREFIX}{dataset}/files/{row['sha256']}/{row['name']}"


def ledger_key(dataset: str) -> str:
    return f"{ARCHIVE_PREFIX}{dataset}/ledger.jsonl"


def _parse(body: bytes) -> list[Row]:
    return [json.loads(line) for line in body.decode().splitlines() if line]


def load_ledger(store: Store, dataset: str) -> list[Row]:
    found = store.get(ledger_key(dataset))
    return _parse(found[0]) if found else []


def add_rows(store: Store, dataset: str, rows: list[Row], *, tries: int = 5) -> int:
    """Append the rows the ledger lacks; returns how many. A concurrent writer's rows are kept."""
    key = ledger_key(dataset)
    for _ in range(tries):
        found = store.get(key)
        held = _parse(found[0]) if found else []
        seen = {json.dumps(r, sort_keys=True) for r in held}
        new = [r for r in rows if json.dumps(r, sort_keys=True) not in seen]
        if not new:
            return 0
        body = "".join(json.dumps(r, sort_keys=True) + "\n" for r in [*held, *new]).encode()
        condition: dict[str, Any] = {"if_match": found[1]} if found else {"if_none_match": True}
        try:
            store.put(key, body, "application/x-ndjson", **condition)
            return len(new)
        except PreconditionFailed:
            continue
    raise RuntimeError(f"{key} kept changing")


def is_held(store: Store, dataset: str, row: Row) -> bool:
    return store.head(file_key(dataset, row)) == (row["bytes"], row["sha256"])


def put_row(store: Store, dataset: str, row: Row, path: Path) -> bool:
    """Upload one file unless the archive has it. The bytes are hashed first, so a damaged copy is never archived."""
    if is_held(store, dataset, row):
        return False
    with path.open("rb") as fh:
        digest = hashlib.file_digest(fh, "sha256").hexdigest()
    if digest != row["sha256"] or path.stat().st_size != row["bytes"]:
        raise ValueError(f"{path} does not match its ledger row")
    kind = mimetypes.guess_type(row["name"])[0] or "application/octet-stream"
    store.put_file(file_key(dataset, row), path, kind, row["sha256"])
    if not is_held(store, dataset, row):
        raise RuntimeError(f"{file_key(dataset, row)} is not in the archive after its upload")
    return True


def check_file(path: Path, row: Row) -> str | None:
    """What is wrong with a file, or None."""
    if not path.is_file():
        return "missing"
    if path.stat().st_size != row["bytes"]:
        return f"{path.stat().st_size} bytes, recorded {row['bytes']}"
    with path.open("rb") as fh:
        if hashlib.file_digest(fh, "sha256").hexdigest() != row["sha256"]:
            return "SHA-256 differs"
    if path.suffix.lower() == ".zip":
        try:
            with zipfile.ZipFile(path) as z:
                bad = z.testzip()
        except (zipfile.BadZipFile, NotImplementedError, zlib.error) as err:
            return f"not a readable ZIP: {err}"
        if bad:
            return f"CRC error in {bad}"
    return None


def files_in(rows: list[Row]) -> list[Row]:
    """One row per distinct file. wqp.py also logs empty windows, which have none."""
    return list({(r["sha256"], r["name"]): r for r in rows if r.get("sha256")}.values())


def local_path(src: Path, dataset: str, row: Row) -> Path:
    return src / dataset / "files" / row["sha256"] / row["name"]


def verify(src: Path, dataset: str) -> list[str]:
    folder = src / dataset
    rows = acq.read_ledger(folder)
    unique = files_in(rows)
    out = [f"{r['name']}: {p}" for r in unique if (p := check_file(local_path(src, dataset, r), r))]
    listed = {local_path(src, dataset, r) for r in unique}
    out += [f"{p.name}: not in the ledger" for p in (folder / "files").rglob("*") if p.is_file() and p not in listed]
    if not rows:
        out.append("the ledger is empty")
    total = sum(r["bytes"] for r in unique)
    urls = len({r["url"] for r in rows if "url" in r})
    print(f"{dataset}: {len(rows)} ledger rows, {len(unique)} files, {urls} URLs, {total} bytes, {len(out)} problems", flush=True)
    return out


def push(store: Store, src: Path, dataset: str) -> tuple[int, int]:
    rows = acq.read_ledger(src / dataset)
    unique = files_in(rows)
    sent = 0
    for r in unique:
        sent += put_row(store, dataset, r, local_path(src, dataset, r))
    return sent, add_rows(store, dataset, rows)


def fetch(store: Store, dataset: str, client: httpx.Client, *, sleep=time.sleep, pause: float = 0.25) -> dict[str, int]:
    """One conditional request per source file; what changed is archived, then removed from this disk."""
    known = {r["url"]: r for r in load_ledger(store, dataset)}
    counts: dict[str, int] = {}
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        sources = acq.DATASETS[dataset](client)
        refused: set[str] = set()
        for i, source in enumerate(sources, 1):
            host = httpx.URL(source.url).host
            try:
                if host in refused:
                    raise acq.Refused(f"{host} refused earlier in this run")
                outcome = acq.acquire(client, folder, source, known, held=lambda r: is_held(store, dataset, r), sleep=sleep)
                if outcome != "unchanged":
                    row = known[source.url]
                    path = folder / "files" / row["sha256"] / row["name"]
                    if problem := check_file(path, row):
                        raise ValueError(f"{source.name}: {problem}")
                    outcome = "new" if put_row(store, dataset, row, path) else "same"
                    add_rows(store, dataset, [row])
                    path.unlink()
            except Exception as err:  # whatever broke one file (source, ZIP, disk or R2), the others are still worth archiving
                outcome = "failed"
                shutil.rmtree(folder, ignore_errors=True)  # its bytes would use up the disk
                if isinstance(err, acq.Refused):
                    refused.add(host)
                print(f"{source.url}: {type(err).__name__}: {err}", file=sys.stderr, flush=True)
            counts[outcome] = counts.get(outcome, 0) + 1
            print(f"{dataset} {i}/{len(sources)} {outcome} {source.name}", flush=True)
            sleep(pause)
    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("verify", "push", "fetch"))
    parser.add_argument("datasets", nargs="+")
    parser.add_argument("--src", type=Path, help="folder acquire.py and wqp.py wrote to")
    parser.add_argument("--target", choices=TARGETS, default="local")
    args = parser.parse_args(argv)
    if args.action != "fetch" and not args.src:
        parser.error(f"{args.action} needs --src")
    if args.action == "fetch" and (unknown := sorted(set(args.datasets) - set(acq.DATASETS))):
        parser.error(f"no sources for {', '.join(unknown)}")
    ok = True
    if args.action == "verify":
        for dataset in args.datasets:
            for problem in verify(args.src, dataset):
                ok = False
                print(f"{dataset}: {problem}", file=sys.stderr, flush=True)
        return 0 if ok else 1
    store = open_store(args.target)
    if args.action == "push":
        for dataset in args.datasets:
            sent, rows = push(store, args.src, dataset)
            print(f"{dataset}: {sent} files uploaded, {rows} ledger rows added", flush=True)
        return 0
    with httpx.Client(headers={"User-Agent": acq.USER_AGENT}, follow_redirects=True, timeout=httpx.Timeout(120, connect=15)) as client:
        for dataset in args.datasets:
            counts = fetch(store, dataset, client)
            print(f"{dataset}: {counts}", flush=True)
            ok = ok and not counts.get("failed")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
