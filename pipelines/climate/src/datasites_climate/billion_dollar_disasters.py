"""climatedata/billion-dollar-disasters: every archived release of NOAA's billion-dollar disaster list (1980-2024).

NOAA stopped updating the list in 2025. Sources: the 21 releases in NCEI accession 0209268 (each file's MD5 matches NOAA's
manifest there, checked 2026-12-03) and the last CSV on NOAA's website, which differs from the last archived release in 26
events and carries no date. The files are final, so each is pinned by SHA-256: a changed file stops the run instead of
replacing what is published. A "TBD" cost is null. Nothing is computed or matched between releases here.
"""

from __future__ import annotations

import csv
import hashlib

import polars as pl

ROOT = "https://www.ncei.noaa.gov/data/oceans/archive/arc0153/0209268"
WEBSITE = "https://www.ncei.noaa.gov/access/billions/events-US-1980-2024.csv"

# accession version, the file's date at NCEI, file, SHA-256
ARCHIVED = [
    ("1.1", "2020-03-11", "events-US-1980-2019.csv", "b858480a001e846a1ff2dcd9a01930c98c108eae4d1c5ed022b8e055891897f4"),
    ("2.2", "2020-04-09", "events-US-1980-2020.csv", "91638916e10819f84c9bf06bd1221a30dc7dbc8d9da687277fcfd182c9d72640"),
    ("3.3", "2020-08-17", "events-US-1980-2020.csv", "b7a8b9db00a187f0b16d134d854096bec3340f1a9ffcbfdf69e8f7914ff40115"),
    ("4.4", "2020-10-08", "events-US-1980-2020.csv", "dc6b5f4284712e61ba55d5f016cbbb7d8b829bf6e96e9f760ed133bc90cca71c"),
    ("5.5", "2021-01-14", "events-US-1980-2020.csv", "0a2518e2c08283ec92b73e775992c08392f42d39fd79cc6a9ccfbe201f688138"),
    ("6.6", "2021-04-29", "events-US-1980-2021.csv", "33d81695514e2bdd1506ed78528d0d6ce079cad87574025d76ed5496a2c3060a"),
    ("7.7", "2021-07-12", "events-US-1980-2021.csv", "27a21ca8797c91176eaba76b37a363fb1f44c85e6b21cdec265592abc2b7f531"),
    ("8.8", "2021-10-15", "events-US-1980-2021.csv", "58579ad2be6d97197aa68f37ce9d88e791017a87b65af4beb2230cbebb2eb824"),
    ("9.9", "2022-01-24", "events-US-1980-2021.csv", "3285edca38829c1f8fad019c7320df556c641ee094e5e1ede1245275ebb17d40"),
    ("10.10", "2022-04-13", "events-US-1980-2021.csv", "98793bdcdc6e6e015ad23d5df0796719b7b80d1fd4c5d0808d42c0f1b06f4865"),
    ("11.11", "2022-07-12", "events-US-1980-2022.csv", "dca297f74ad526969139ec4197c834f083c6ca271f39af722ab1db1f0994667f"),
    ("12.12", "2022-10-20", "events-US-1980-2022.csv", "d0e6cefd08eb3019abd37464888764434c6096ed438b5c45429c5fe717c4eff0"),
    ("13.13", "2023-01-12", "events-US-1980-2022.csv", "4b979918926823b641f41332b70f40c381ff6cffb39698bf36f4786fbc63398c"),
    ("14.14", "2023-05-10", "events-US-1980-2023.csv", "6a3c833d2b6abca637d5468930a3d2df593d6d622b56a1c957960abfdf38e507"),
    ("15.15", "2023-07-26", "events-US-1980-2023.csv", "512c17a3a5c7785d91b76a489bba5b5bfc715e230129d60638c05519b251d1c9"),
    ("16.16", "2023-11-13", "events-US-1980-2023.csv", "e15e5f34da56c1862dd899ae65fb0c6a232b47a850bddde7c26d9f664f48644f"),
    ("17.17", "2024-01-11", "events-US-1980-2023.csv", "21182f6b432e915f6b375c2641fd8a370ff55882e97fac50f42bdb4af61156d0"),
    ("18.18", "2024-04-25", "events-US-1980-2024-Q1.csv", "b8401e0f52c0e2016b66e3c35fdd2449a9faee45a33629b983f6c9c5e1f78d78"),
    ("19.19", "2024-07-12", "events-US-1980-2024-Q2.csv", "ca4deb696dd7664f90b3942e674b6c73b2a5109938828a7f33edee6cc05b5041"),
    ("20.20", "2024-11-04", "events-US-1980-2024-Q3.csv", "c2d040e637d18cd6f5c255b8182ba77334bccb9bfb1abb668e59d675c92a66d2"),
    ("21.21", "2025-01-10", "events-US-1980-2024-Q4.csv", "edead6d7f2be85186b67150e2eddca2e836246d0587186d6619481f2e4b175f8"),
]  # fmt: skip
RELEASES: dict[str, tuple[str | None, str, str]] = {
    **{
        v: (day, f"{ROOT}/{v}/data/0-data/{name}", sha)
        for v, day, name, sha in ARCHIVED
    },
    "website": (
        None,
        WEBSITE,
        "fbe9bbcba93bd90e8e49aed9ca6f93869c5d136b1903ea00c50f8bc9ef36b976",
    ),
}
RESOURCES = {release: url for release, (_, url, _) in RELEASES.items()}

START = ["Name", "Disaster", "Begin Date", "End Date"]
WITH_UNADJUSTED = [
    *START,
    "CPI-Adjusted Cost",
    "Unadjusted Cost",
    "Deaths",
]  # from 19.19
ADJUSTED_ONLY = [*START, "Total CPI-Adjusted Cost (Millions of Dollars)", "Deaths"]
SCHEMA = {
    "release": pl.Utf8, "event": pl.Int64, "released": pl.Utf8, "name": pl.Utf8, "disaster": pl.Utf8,
    "begin_date": pl.Utf8, "end_date": pl.Utf8, "cost_adjusted": pl.Float64, "cost_unadjusted": pl.Float64,
    "deaths": pl.Int64, "status": pl.Utf8, "source_url": pl.Utf8, "source_sha256": pl.Utf8,
}  # fmt: skip


def _cost(text: str) -> float | None:
    return None if text == "TBD" else float(text)


def _day(text: str) -> str:
    if len(text) != 8 or not text.isdigit():
        raise ValueError(f"bad date {text!r}")
    return f"{text[:4]}-{text[4:6]}-{text[6:]}"


def read_release(release: str, body: bytes) -> list[dict]:
    released, url, sha = RELEASES[release]
    lines = list(csv.reader(body.decode("ascii").splitlines()))
    try:
        top = next(i for i, row in enumerate(lines) if row[:4] == START)
    except StopIteration:
        raise ValueError(f"release {release}: no header row") from None
    header = lines[top]
    if header not in (WITH_UNADJUSTED, ADJUSTED_ONLY):
        raise ValueError(f"release {release}: unexpected columns {header}")
    rows = []
    for event, row in enumerate((r for r in lines[top + 1 :] if r), 1):
        if len(row) != len(header):
            raise ValueError(f"release {release}: event {event} has {len(row)} fields")
        rows.append({
            "release": release, "event": event, "released": released, "name": row[0], "disaster": row[1],
            "begin_date": _day(row[2]), "end_date": _day(row[3]), "cost_adjusted": _cost(row[4]),
            "cost_unadjusted": _cost(row[5]) if header == WITH_UNADJUSTED else None, "deaths": int(row[-1]),
            "status": "original", "source_url": url, "source_sha256": sha,
        })  # fmt: skip
    return rows


def transform(raw: dict[str, bytes]) -> pl.DataFrame:
    rows: list[dict] = []
    for release, (_, url, sha) in RELEASES.items():
        got = hashlib.sha256(raw[release]).hexdigest()
        if got != sha:
            raise ValueError(
                f"{url}: SHA-256 {got}, expected {sha}; NOAA's final file has changed, so review it before publishing"
            )
        rows += read_release(release, raw[release])
    return pl.DataFrame(rows, schema=SCHEMA)
