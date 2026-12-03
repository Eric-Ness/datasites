"""Preserve original source files: stream them to disk, checksum them and log where they came from.

    python -m datasites_core.acquire --dest D:/datasites-archive svi eji

Layout under <dest>/<dataset>/:
    files/<sha256>/<name>   the original bytes; a source that rewrites a file adds a new copy, never replaces one
    ledger.jsonl            one line per file acquired: URL, retrieval time, Last-Modified, ETag, size, SHA-256
    failures.jsonl          one line per file that could not be acquired, with the reason
    partial/                downloads in progress; a rerun resumes them

Reruns ask with If-None-Match/If-Modified-Since, so unchanged files cost a 304. A 403 stops that host for the rest of the run
(a refusal is respected, not worked around); 429 and 5xx wait as asked, then retry.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import quote, unquote, urljoin, urlsplit

import httpx

from .fetch import RETRY_STATUSES, retry_after_seconds
from .contracts import repo_root

USER_AGENT = "datasites-client"
CHUNK = 1 << 20
MAX_WAIT = 20 * 60


class Refused(Exception):
    """The host answered 403."""


@dataclass(frozen=True)
class Source:
    url: str
    name: str
    size: int | None = None  # when the archive states it
    md5: str | None = None


def _request(client: httpx.Client, url: str, headers: dict[str, str] | None = None, *, tries: int = 5, sleep=time.sleep):
    """A streamed GET with waits for 429/5xx and dropped connections. The caller closes the response."""
    wait = 5.0
    for attempt in range(tries):
        last = attempt == tries - 1
        try:
            res = client.send(client.build_request("GET", url, headers=headers), stream=True)
        except httpx.TransportError:
            if last:
                raise
            sleep(wait)
        else:
            if res.status_code == 403:
                res.close()
                raise Refused(url)
            if res.status_code not in RETRY_STATUSES or last:
                return res
            asked = retry_after_seconds(res.headers.get("retry-after"))
            res.close()
            sleep(min(wait if asked is None else asked, MAX_WAIT))
        wait *= 3
    raise AssertionError("unreachable")


def _text(client: httpx.Client, url: str) -> str:
    res = _request(client, url)
    try:
        res.raise_for_status()
        return res.read().decode("utf-8", "replace")
    finally:
        res.close()


def read_ledger(folder: Path) -> list[dict[str, Any]]:
    path = folder / "ledger.jsonl"
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:  # the last line of a killed run
            continue
    return rows


def _append(path: Path, row: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(row, sort_keys=True) + "\n")


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name).lstrip(".") or "file"


def acquire(client: httpx.Client, folder: Path, source: Source, known: dict[str, dict[str, Any]], *, held: Callable | None = None, sleep=time.sleep) -> str:
    """Fetch one file. Returns "unchanged", "same" (new response, bytes already held) or "new".

    `held` says whether a ledger row's file is still kept, when that is somewhere other than this folder."""
    (folder / "partial").mkdir(parents=True, exist_ok=True)
    before = known.get(source.url)
    have_it = held or (lambda row: (folder / "files" / row["sha256"] / row["name"]).exists())
    kept = bool(before) and have_it(before)
    headers = {"Accept-Encoding": "identity"}
    if kept:
        if before.get("etag"):
            headers["If-None-Match"] = before["etag"]
        elif before.get("last_modified"):
            headers["If-Modified-Since"] = before["last_modified"]
        elif source.md5 and before.get("md5") == source.md5:
            return "unchanged"
    key = hashlib.sha256(source.url.encode()).hexdigest()[:16]
    part, note = folder / "partial" / f"{key}.part", folder / "partial" / f"{key}.json"
    stalls, validator = 0, None
    while stalls < 6:
        have = part.stat().st_size if part.exists() else 0
        tag = json.loads(note.read_text(encoding="utf-8")).get("validator") if have and note.exists() else None
        ask = dict(headers)
        if have and (tag or source.md5):  # resume only if the source, or a checksum afterwards, proves it is the same file
            ask = {"Accept-Encoding": "identity", "Range": f"bytes={have}-", **({"If-Range": tag} if tag else {})}
        res = _request(client, source.url, ask, sleep=sleep)
        try:
            if res.status_code == 304:
                return "unchanged"
            if res.status_code == 416:
                part.unlink(missing_ok=True)
                stalls += 1
                continue
            res.raise_for_status()
            resumed = res.status_code == 206 and res.headers.get("content-range", "").startswith(f"bytes {have}-")
            if res.status_code == 206 and not resumed:
                part.unlink(missing_ok=True)
                stalls += 1
                continue
            etag = res.headers.get("etag")
            validator = etag if etag and not etag.startswith("W/") else res.headers.get("last-modified")
            note.write_text(json.dumps({"url": source.url, "validator": validator}), encoding="utf-8")
            length = res.headers.get("content-length")
            coding = res.headers.get("content-encoding", "identity")
            total = int(length) + (have if resumed else 0) if length and coding == "identity" else None
            with part.open("ab" if resumed else "wb") as fh:
                for chunk in res.iter_bytes():
                    fh.write(chunk)
            if total is not None and part.stat().st_size != total:
                raise httpx.ReadError(f"got {part.stat().st_size} of {total} bytes")
            break
        except httpx.TransportError:
            grew = part.exists() and part.stat().st_size > have
            stalls = 0 if grew and (validator or source.md5) else stalls + 1  # a slow host that makes progress is not a failure
            if stalls == 6:
                raise
            sleep(10 * (stalls + 1))
        finally:
            res.close()
    else:
        raise RuntimeError("could not get a complete file")
    sha, md5 = hashlib.sha256(), hashlib.md5()
    with part.open("rb") as fh:
        while block := fh.read(CHUNK):
            sha.update(block)
            md5.update(block)
    size = part.stat().st_size
    if (source.size is not None and size != source.size) or (source.md5 and md5.hexdigest() != source.md5):
        part.unlink()
        raise ValueError(f"does not match the archive's stated size or MD5 ({size} bytes, md5 {md5.hexdigest()})")
    final = folder / "files" / sha.hexdigest() / source.name
    outcome = "same" if final.exists() else "new"
    final.parent.mkdir(parents=True, exist_ok=True)
    part.replace(final)
    note.unlink(missing_ok=True)
    row = {
        "url": source.url, "name": source.name, "sha256": sha.hexdigest(), "md5": md5.hexdigest(), "bytes": size, "etag": etag,
        "last_modified": res.headers.get("last-modified"), "retrieved_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }  # fmt: skip
    _append(folder / "ledger.jsonl", row)
    known[source.url] = row
    return outcome


# --- what to fetch per dataset -------------------------------------------------------------------------------------


def _named(urls: Iterable[str]) -> list[Source]:
    return [Source(u, _safe(unquote(urlsplit(u).path.rsplit("/", 1)[-1]))) for u in urls]


def _inventory(dataset: str) -> dict[str, Any]:
    doc = json.loads((repo_root() / "docs/research/at-risk/inventory.json").read_text(encoding="utf-8"))
    return next(d for d in doc["datasets"] if d["id"] == dataset)


def _zenodo(client: httpx.Client, record: int) -> list[Source]:
    doc = json.loads(_text(client, f"https://zenodo.org/api/records/{record}"))
    base = f"https://zenodo.org/api/records/{record}"
    files = [Source(f"{base}/files/{quote(f['key'])}/content", _safe(f["key"]), f["size"], f["checksum"].removeprefix("md5:")) for f in doc["files"]]
    return [Source(base, f"zenodo-{record}.json"), *files]


def links(html: str, base: str) -> list[str]:
    """Links that go down from a directory listing."""
    out = {urljoin(base, href) for href in re.findall(r'href="([^"?#]+)"', html)}
    return sorted(u for u in out if u.startswith(base) and u != base)


def ejscreen(client):
    """Zenodo serves about 50 KB/s; the Internet Archive item holds the same ZIPs (equal MD5s on 2026-12-02) except 2019."""
    item = "fed-archive-epa-combined-2026"
    fast = {f["name"]: f.get("md5") for f in json.loads(_text(client, f"https://archive.org/metadata/{item}"))["files"]}
    files = [
        replace(s, url=f"https://archive.org/download/{item}/{s.name}") if s.md5 and fast.get(s.name) == s.md5 else s
        for s in _zenodo(client, 14767363)
    ]
    return sorted(files, key=lambda s: "zenodo.org" in s.url)  # the slow ones last


def eji(client):
    d = "https://eji.cdc.gov/Documents/Data"
    page = "https://www.atsdr.cdc.gov/place-health/media/pdfs/2024/10/EJI_2024_Technical_Documentation.pdf"
    official = [f"{d}/{y}/{y}_{k}/EJI_{y}_United_States_{e}.zip" for y in (2022, 2024) for k, e in (("CSV", "CSV"), ("DBS", "GDB"))]
    return _named([*official, f"{d}/2022/EJI_2022_Data_Dictionary_508.pdf", page]) + _zenodo(client, 14675861)


def svi(client):
    d, urls = "https://svi.cdc.gov/Documents/Data", []
    for y in (2000, 2010, 2014, 2016, 2018, 2020, 2022):
        urls += [f"{d}/{y}/csv/states/SVI_{y}_US.csv", f"{d}/{y}/csv/states_counties/SVI_{y}_US_county.csv", f"{d}/{y}/db/states/SVI_{y}_US.zip"]
    urls += [f"{d}/2022/csv/zcta/SVI_2022_US_ZCTA.csv", f"{d}/2022/csv/states/PuertoRico.csv"]
    media = "https://www.atsdr.cdc.gov/place-health/media/pdfs/2024"
    urls += [f"{media}/10/SVI2022Documentation.pdf", f"{media}/Comparison-of-Source-Data-and-Variables.csv"]
    return _named(urls) + _zenodo(client, 14848086)


def tri(client):
    basic = "https://data.epa.gov/efservice/downloads/tri/mv_tri_basic_download"
    years = [Source(f"{basic}/{y}_US/csv", f"tri_basic_{y}_US.csv") for y in range(1987, 2025)]
    page = "https://www.epa.gov/system/files/documents/2025-09/basic_data_files_documentation_august_2024.pdf"
    return _named([*(f["url"] for f in _inventory("tri")["files"]), page]) + years


def echo(client):
    return _named(f["url"] for f in _inventory("echo")["files"])


def billion_dollar_disasters(client):
    urls = [f"https://www.ncei.noaa.gov/access/billions/events-US-1980-{y}.csv" for y in range(2017, 2025)]
    root = "https://www.ncei.noaa.gov/data/oceans/archive/arc0153/0209268/"
    out = _named(urls)
    for n in range(1, 22):
        release = f"{n}.{n}"
        base = f"{root}{release}/data/0-data/"
        found = [Source(u, _safe(f"v{release}-{unquote(u.rsplit('/', 1)[-1])}")) for u in links(_text(client, base), base) if not u.endswith("/")]
        if not found:
            raise ValueError(f"release {release} lists no files")
        out += [Source(f"{root}0209268.{release}.xml", f"v{release}-metadata.xml"), *found]
    return out


def food_security(client):
    media = "https://www.ers.usda.gov/media"
    charts = ("6985/foodsecurepie", "6986/householdpie", "6987/insecurity", "6988/mapdata", "6990/trends", "6991/verylow")
    out = _named(f"{media}/{c}.xlsx" for c in charts)
    docs = links(_text(client, techdocs := "https://www2.census.gov/programs-surveys/cps/techdocs/"), techdocs)
    for y in range(2010, 2025):
        base = f"https://www2.census.gov/programs-surveys/cps/datasets/{y}/supp/"
        wanted = re.compile(rf"/(dec{y % 100:02d}(pub|hhrep)\.zip|cps_foodsecurity[^/]*|cpsdec(20)?{y % 100:02d}[^/]*)$")
        found = [u for u in links(_text(client, base), base) if wanted.search(u)]
        if not any(u.endswith("pub.zip") for u in found):
            raise ValueError(f"{base} lists no public-use file")
        manual = [u for u in docs if re.search(rf"/cpsdec(20)?{y % 100:02d}\.pdf$", u)]  # 2011 alone is cpsdec2011.pdf
        if not manual:
            raise ValueError(f"{techdocs} lists no December {y} documentation")
        out += _named([*found, *manual])
    return out


def embassy_air(client):
    bucket, token, out = "https://s3-us-west-1.amazonaws.com/files.airnowtech.org", None, []
    ns = "{http://s3.amazonaws.com/doc/2006-03-01/}"
    while True:
        url = f"{bucket}?list-type=2&prefix=airnow/EmbassyHistorical/&max-keys=1000" + (f"&continuation-token={quote(token, safe='')}" if token else "")
        page = ET.fromstring(_text(client, url))
        for item in page.iter(f"{ns}Contents"):
            key = item.findtext(f"{ns}Key")
            if int(item.findtext(f"{ns}Size")) and key.lower().endswith(".csv"):
                out.append(Source(f"https://files.airnowtech.org/{quote(key)}", _safe(key.removeprefix("airnow/EmbassyHistorical/").replace("/", "__"))))
        token = page.findtext(f"{ns}NextContinuationToken")
        if not token:
            return out


def future_risk_index(client):
    repo = "https://raw.githubusercontent.com/fulton-ring/nri-future-risk/main/public"
    return _named([
        f"{repo}/NRI_Future_Risk_Master_Datasheet_12052024.xlsx", f"{repo}/NRI_Data_Dictionary.xlsx",
        "https://raw.githubusercontent.com/fulton-ring/nri-future-risk/main/LICENSE",
        "https://eelp.law.harvard.edu/wp-content/uploads/2025/03/NRI_Future_Risk_Technical_Document.pdf",
    ])  # fmt: skip


DATASETS: dict[str, Callable[[httpx.Client], list[Source]]] = {
    f.__name__.replace("_", "-"): f
    for f in (ejscreen, eji, tri, echo, svi, billion_dollar_disasters, food_security, embassy_air, future_risk_index)
}


def run(dataset: str, dest: Path, client: httpx.Client, *, min_free_gb: float, pause: float, sleep=time.sleep) -> bool:
    folder = dest / dataset
    folder.mkdir(parents=True, exist_ok=True)
    known = {row["url"]: row for row in read_ledger(folder)}
    sources = DATASETS[dataset](client)
    counts: dict[str, int] = {}
    refused: set[str] = set()
    for i, source in enumerate(sources, 1):
        host = urlsplit(source.url).netloc
        if shutil.disk_usage(dest).free < min_free_gb * 1e9:
            raise RuntimeError(f"less than {min_free_gb:g} GB free on {dest}; stopping")
        try:
            if host in refused:
                raise Refused(f"{host} refused earlier in this run")
            outcome = acquire(client, folder, source, known, sleep=sleep)
        except (Refused, httpx.HTTPError, ValueError, RuntimeError) as err:
            outcome = "failed"
            if isinstance(err, Refused):
                refused.add(host)
            stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            _append(folder / "failures.jsonl", {"url": source.url, "at": stamp, "reason": f"{type(err).__name__}: {err}"})
        counts[outcome] = counts.get(outcome, 0) + 1
        if i % 100 == 0 or source.size is not None or outcome == "failed" or len(sources) < 100:
            print(f"{dataset} {i}/{len(sources)} {outcome} {source.name}", flush=True)
        sleep(pause)
    print(f"{dataset}: {len(sources)} files: {counts}", flush=True)
    return not counts.get("failed")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("datasets", nargs="+", choices=sorted(DATASETS))
    parser.add_argument("--dest", type=Path, required=True)
    parser.add_argument("--min-free-gb", type=float, default=50)
    parser.add_argument("--pause", type=float, default=0.25, help="seconds between files")
    args = parser.parse_args(argv)
    ok = True
    timeout = httpx.Timeout(120, connect=15)
    with httpx.Client(headers={"User-Agent": USER_AGENT}, follow_redirects=True, timeout=timeout) as client:
        for dataset in args.datasets:
            try:
                ok = run(dataset, args.dest, client, min_free_gb=args.min_free_gb, pause=args.pause) and ok
            except (Refused, httpx.HTTPError, ValueError) as err:
                ok = False
                print(f"{dataset}: could not list its files: {type(err).__name__}: {err}", file=sys.stderr, flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
