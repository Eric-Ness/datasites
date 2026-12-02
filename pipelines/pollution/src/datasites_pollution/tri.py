"""pollutiondata/toxic-releases: EPA Toxics Release Inventory releases by county, state and nation (1987 on).

Source: the Basic Plus ZIPs, one per reporting year (36 to 72 MB, about 2.3 GB in all), linked from PAGE. Each holds
ten tab-delimited files; only file 1a is read (one row per facility and chemical: on-site releases by medium and the
off-site transfer totals). The other columns, which include people's names and phone numbers, are never kept.

- Pounds are EPA's "TOTAL" columns, which turn range codes into their midpoints. Dioxins are reported in grams and are
  converted. Form A reports carry no amounts and count as reports only.
- EPA's "TOTAL ON-SITE LAND RELEASES" includes underground injection, so land is that total less injection.
- EPA's water and on-site totals here add up only the first six receiving streams (A to F) of a report. Streams G to I
  are in the file too and are added. Reports with ten or more streams stay short by a few pounds (339 pounds a year
  nationally at most), and 36 reports of 1987-1995 lack pounds that EPA's Basic Data Files have (1.43 million pounds
  in 1995, 0.1 million or less in other years). scripts/verify/pollution.mjs holds both to those amounts.
- Counties are named in text without FIPS codes, so names are matched to the location registry. A name that matches
  nothing counts toward its state and the nation only; the run fails if those exceed MAX_UNMATCHED of a year's rows.
- EPA serves Last-Modified but no ETag. A year whose Last-Modified hasn't changed since the published version reuses
  that version's rows, so a normal run makes one small request per year. collect() aggregates, because the yearly
  files are too big to pass through the engine whole; transform() only reads the tables back.
"""

from __future__ import annotations

import io
import re
import sys
import tempfile
import time
import unicodedata
import zipfile
from functools import cache
from pathlib import Path
from typing import Any, BinaryIO
from urllib.parse import urljoin

import httpx
import polars as pl

from datasites_core import fetch, geo

PAGE = "https://www.epa.gov/toxics-release-inventory-tri-program/tri-basic-plus-data-files-calendar-years-1987-present"
FIRST_YEAR = 1987
GRAMS_PER_POUND = 453.59237
MAX_UNMATCHED = 0.002
MAX_REALIGNED = 10
AMOUNTS = {
    "air": "TOTAL AIR EMISSIONS",
    "water": "TOTAL SURFACE WATER DISCHARGE",
    "underground": "TOTAL ON-SITE UNDERGROUND INJECTION",
    "land": "TOTAL ON-SITE LAND RELEASES",
    "on_site": "TOTAL ON-SITE RELEASES",
    "off_site": "TOTAL TRANSFERRED OFF SITE FOR DISPOSAL",
}
MORE_STREAMS = [f"TOTAL DISCHARGES TO STREAM {x}" for x in "GHI"]
TEXT = {
    "form": "FORM TYPE",
    "year": "REPORTING YEAR",
    "trifd": "TRIFD",
    "county": "FACILITY COUNTY",
    "state": "FACILITY STATE",
    "classification": "CLASSIFICATION",
    "unit": "UNIT OF MEASURE",
    "hap": "HAZARDOUS AIR POLLUTANT - HAPS",
    "carcinogen": "CARCINOGEN",
    "pfas": "PFAS_IND",
}
GROUPS = {
    "all": pl.lit(True),
    "carcinogen": pl.col("carcinogen") == "YES",
    "hazardous-air-pollutant": pl.col("hap") == "YES",
    "pbt": pl.col("classification").is_in(["PBT", "DIOXIN"]),
    "pfas": pl.col("pfas") == "YES",
}
SCHEMA = {
    "year": pl.Utf8, "location": pl.Utf8, "chemicals": pl.Utf8,
    "facilities": pl.Int64, "reports": pl.Int64, "form_a_reports": pl.Int64,
    **{c: pl.Float64 for c in (*AMOUNTS, "total")},
    "source_url": pl.Utf8, "source_modified": pl.Utf8,
}  # fmt: skip
COLUMNS = list(SCHEMA)

# Names the registry can't match: former counties, and places EPA names its own way.
SPECIAL = {
    ("AK", "ANCHORAGEBOROUGH"): "02020",
    ("AK", "PRINCEOFWALESKETCHIKAN"): "02201", ("AK", "PRINCEOFWALESOUTERKETCHIKAN"): "02201",
    ("AK", "VALDEZCORDOVA"): "02261", ("AK", "WADEHAMPTON"): "02270", ("AK", "SKAGWAYYAKUTATANGOON"): "02231",
    ("AK", "WRANGELLPETERSBURG"): "02280", ("AK", "SKAGWAYHOONAHANGOON"): "02232",
    ("AS", "EASTERN"): "60010", ("AS", "WESTERN"): "60050",
    ("GU", "GUAM"): "66010", ("MP", "SAIPAN"): "69110", ("MP", "ROTA"): "69100", ("MP", "TINIAN"): "69120",
    ("CT", "FAIRFIELD"): "09001", ("CT", "HARTFORD"): "09003", ("CT", "LITCHFIELD"): "09005",
    ("CT", "MIDDLESEX"): "09007", ("CT", "NEWHAVEN"): "09009", ("CT", "NEWLONDON"): "09011",
    ("CT", "TOLLAND"): "09013", ("CT", "WINDHAM"): "09015",
    ("NV", "CARSONCITYCITY"): "32510",
    ("SD", "SHANNON"): "46113",
    ("VA", "BEDFORDCITY"): "51515",
    ("VI", "STCROIX"): "78010", ("VI", "STJOHN"): "78020", ("VI", "STTHOMAS"): "78030",
}  # fmt: skip
KIND = re.compile(
    r"\s+(COUNTY|PARISH|CITY AND BOROUGH|BOROUGH|CENSUS AREA|MUNICIPIO|MUNICIPALITY|ISLAND|DISTRICT)$"
)


# --- the source ---------------------------------------------------------------------------------------------


def year_links(html: str) -> dict[int, str]:
    out: dict[int, str] = {}
    for path, year in re.findall(r'"([^"]*/us_(\d{4})(?:_\d+)?\.zip)"', html, re.I):
        url = urljoin(PAGE, path)
        if out.setdefault(int(year), url) != url:
            raise ValueError(f"TRI: two files for {year}: {out[int(year)]} and {url}")
    if not out:
        raise ValueError("TRI: the Basic Plus page lists no us_<year>.zip")
    expected = set(range(FIRST_YEAR, max(out) + 1))
    if set(out) != expected:
        raise ValueError(
            f"TRI: the Basic Plus page is missing {sorted(expected - set(out))}, or lists unexpected {sorted(set(out) - expected)}"
        )
    return out


def probe(url: str) -> str:
    """The file's Last-Modified time, from a one-byte request."""
    modified = fetch.request(
        url, headers={"Range": "bytes=0-0"}, timeout=60
    ).headers.get("last-modified")
    if not modified:
        raise RuntimeError(
            f"{url}: no Last-Modified, so an unchanged year can't be recognised"
        )
    return modified


def download(url: str, dest: Path, attempts: int = 4) -> str:
    """Streams url to dest; returns the Last-Modified it was served with."""
    for attempt in range(1, attempts + 1):
        try:
            with httpx.stream(
                "GET",
                url,
                headers={"User-Agent": fetch.user_agent()},
                timeout=httpx.Timeout(300, connect=30),
                follow_redirects=True,
            ) as res:
                res.raise_for_status()
                with dest.open("wb") as out:
                    for chunk in res.iter_bytes(1 << 20):
                        out.write(chunk)
                return res.headers.get("last-modified", "")
        except (httpx.TransportError, httpx.HTTPStatusError) as err:
            status = getattr(getattr(err, "response", None), "status_code", None)
            if attempt == attempts or (status is not None and status < 500):
                raise RuntimeError(
                    f"{url}: download failed ({type(err).__name__}{f' {status}' if status else ''})"
                ) from None
            time.sleep(10 * attempt)
    raise AssertionError("unreachable")


# --- places ---------------------------------------------------------------------------------------------------


def squash(name: str) -> str:
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Z0-9]", "", plain.upper())


@cache
def registry_names() -> dict[tuple[str, str], str]:
    """(state, squashed name) -> location id. Full names win; short names ("KANE") only where one place has them."""
    full: dict[tuple[str, str], str] = {}
    short: dict[tuple[str, str], set[str]] = {}
    for loc_id, loc in geo.load().items():
        if loc["level"] != "us-county":
            continue
        state = loc["parent"].removeprefix("us-").upper()
        full[(state, squash(loc["name"]))] = loc_id
        full.setdefault(
            (state, squash(loc["name"][:25])), loc_id
        )  # EPA cuts names at 25 characters
        short.setdefault((state, squash(KIND.sub("", loc["name"].upper()))), set()).add(
            loc_id
        )
    return {**{k: next(iter(v)) for k, v in short.items() if len(v) == 1}, **full}


def county_id(state: str, county: str) -> str | None:
    """EPA's county text -> location id, or None. EPA writes "KANE", "BALTIMORE (CITY)", "PONCE MUNICIPIO"; its
    suffixes are sometimes wrong ("JUNEAU BOROUGH" in Wisconsin), so the bare name is tried last."""
    names = registry_names()
    bare = KIND.sub("", county.upper().strip())
    for key in (squash(county), squash(bare)):
        if special := SPECIAL.get((state, key)):
            return f"us-county-{special}"
        if found := names.get((state, key)):
            return found
    return None


# --- aggregating one year -------------------------------------------------------------------------------------


def realign(src: BinaryIO, dst: BinaryIO, year: str) -> int:
    """Copies file 1a, removing stray tabs inside a text field (one row each in 2016, 2020 and 2022). The stray tab
    sits after the facility's state and before the amounts, so cells are counted from both ends; read_1a's checks
    then confirm the row. A row with too few cells stops the run."""
    header = src.readline()
    dst.write(header)
    names = header.rstrip(b"\r\n").split(b"\t")
    left = (
        next(
            (
                i
                for i, n in enumerate(names)
                if n.endswith(b" " + TEXT["state"].encode())
            ),
            -1,
        )
        + 1
    )
    tabs = len(
        names
    )  # each row ends in one spare cell, so it has as many tabs as the header has names
    fixed = 0
    for line in src:
        extra = line.count(b"\t") - tabs
        if extra:
            if extra < 0 or extra > 3:
                raise ValueError(
                    f"TRI {year}: a row has {line.count(b'\t') + 1} cells, expected {tabs + 1}"
                )
            cells = line.split(b"\t")
            line = b"\t".join([*cells[:left], *cells[left + extra :]])
            fixed += 1
        dst.write(line)
    if fixed > MAX_REALIGNED:
        raise ValueError(
            f"TRI {year}: {fixed} rows have stray tabs (the file's layout may have changed)"
        )
    return fixed


def read_1a(path: Path, year: str) -> pl.DataFrame:
    frame = pl.scan_csv(
        path,
        separator="\t",
        quote_char=None,
        infer_schema=False,
        encoding="utf8-lossy",
        truncate_ragged_lines=True,
    )
    by_name: dict[str, str] = {}
    for col in frame.collect_schema().names():
        by_name.setdefault(re.sub(r"^\d+\.?\s+", "", col).strip(), col)
    missing = [
        n
        for n in (*TEXT.values(), *AMOUNTS.values(), *MORE_STREAMS)
        if n not in by_name
    ]
    if missing:
        raise ValueError(f"TRI {year}: file 1a has no column {missing}")
    df = frame.select(
        *(
            pl.col(by_name[n]).str.strip_chars().fill_null("").alias(a)
            for a, n in TEXT.items()
        ),
        *(pl.col(by_name[n]).str.strip_chars().alias(a) for a, n in AMOUNTS.items()),
        *(pl.col(by_name[n]).str.strip_chars().alias(n) for n in MORE_STREAMS),
    ).collect()
    df = df.with_columns(
        pl.col("classification", "unit", "hap", "carcinogen", "pfas").str.to_uppercase()
    )
    for column, allowed in (
        ("year", {year}),
        ("form", {"R", "A"}),
        ("unit", {"POUNDS", "GRAMS"}),
        ("classification", {"TRI", "PBT", "DIOXIN"}),
        *((flag, {"YES", "NO"}) for flag in ("hap", "carcinogen", "pfas")),
    ):
        odd = set(df[column].unique()) - allowed
        if odd:
            raise ValueError(
                f"TRI {year}: unexpected {column} {sorted(odd)[:5]} (the file's layout may have changed)"
            )
    if set(df.filter(pl.col("classification") == "DIOXIN")["unit"].unique()) - {
        "GRAMS"
    }:
        raise ValueError(f"TRI {year}: dioxins not in grams")
    factor = pl.when(pl.col("unit") == "GRAMS").then(1 / GRAMS_PER_POUND).otherwise(1.0)
    df = df.with_columns(
        *(
            pl.when(pl.col(a) == "")
            .then(None)
            .otherwise(pl.col(a))
            .cast(pl.Float64)
            .fill_null(0.0)
            .mul(factor)
            .alias(a)
            for a in (*AMOUNTS, *MORE_STREAMS)
        )
    )
    more = pl.sum_horizontal(MORE_STREAMS)
    df = df.with_columns(pl.col("water") + more, pl.col("on_site") + more).drop(
        MORE_STREAMS
    )
    # EPA's on-site land total includes underground injection; here the four media don't overlap.
    df = df.with_columns((pl.col("land") - pl.col("underground")).alias("land"))
    if len(below := df.filter(pl.col("land") < -1)):
        raise ValueError(
            f"TRI {year}: underground injection is more than the land total in {len(below)} rows"
        )
    off = df.filter(
        (
            pl.sum_horizontal("air", "water", "underground", "land") - pl.col("on_site")
        ).abs()
        > 1
    )
    if len(off) > len(df) * 0.001:
        raise ValueError(
            f"TRI {year}: air, water, underground and land don't add up to the on-site total in {len(off)} of {len(df)} rows"
        )
    return df


def aggregate(path: Path, year: str, url: str, modified: str) -> pl.DataFrame:
    df = read_1a(path, year)
    states = {
        loc["usps"]: loc_id
        for loc_id, loc in geo.load().items()
        if loc["level"] == "us-state" and loc.get("usps")
    }
    places = df.select("state", "county").unique()
    places = places.with_columns(
        pl.Series(
            "county_loc", [county_id(s, c) for s, c in places.rows()], dtype=pl.Utf8
        ),
        pl.col("state")
        .replace_strict(states, default=None, return_dtype=pl.Utf8)
        .alias("state_loc"),
    )
    df = df.join(places, on=["state", "county"], how="left").with_columns(
        pl.lit("usa").alias("nation")
    )
    unmatched = df.filter(pl.col("county_loc").is_null())
    if len(unmatched):
        named = (
            unmatched.group_by("state", "county")
            .len()
            .sort("len", descending=True)
            .rows()
        )
        print(
            f"TRI {year}: {len(unmatched)} rows in no known county: {named[:8]}",
            file=sys.stderr,
            flush=True,
        )
    if len(unmatched) > len(df) * MAX_UNMATCHED:
        raise ValueError(
            f"TRI {year}: {len(unmatched)} of {len(df)} rows are in no known county"
        )
    lost = df.filter(pl.col("state_loc").is_null())
    if len(lost):
        raise ValueError(f"TRI {year}: unknown states {sorted(lost['state'].unique())}")
    parts = []
    for group, keep in GROUPS.items():
        rows = df.filter(keep)
        for place in ("county_loc", "state_loc", "nation"):
            parts.append(
                rows.filter(pl.col(place).is_not_null())
                .group_by(pl.col(place).alias("location"))
                .agg(
                    pl.lit(group).first().alias("chemicals"),
                    pl.col("trifd").n_unique().cast(pl.Int64).alias("facilities"),
                    pl.len().cast(pl.Int64).alias("reports"),
                    (pl.col("form") == "A")
                    .sum()
                    .cast(pl.Int64)
                    .alias("form_a_reports"),
                    *(
                        pl.col(a).sort().sum() for a in AMOUNTS
                    ),  # sorted, so a float sum doesn't depend on row order
                )
            )
    out = pl.concat(parts).with_columns(
        pl.lit(year).alias("year"),
        (pl.col("on_site") + pl.col("off_site")).alias("total"),
        pl.lit(url).alias("source_url"),
        pl.lit(modified).alias("source_modified"),
    )
    return (
        out.with_columns(pl.col(*AMOUNTS, "total").round(4))
        .select(COLUMNS)
        .sort("location", "chemicals")
    )


def read_zip(
    zip_path: Path, year: str, url: str, modified: str, workdir: Path
) -> pl.DataFrame:
    with zipfile.ZipFile(zip_path) as zf:
        members = [
            m
            for m in zf.namelist()
            if re.fullmatch(rf"(?i)(?:.*/)?us_1a_{year}\.txt", m)
        ]
        if len(members) != 1:
            raise ValueError(f"TRI {year}: expected one file 1a, found {zf.namelist()}")
        text = workdir / f"{year}.txt"
        with zf.open(members[0]) as src, text.open("wb") as dst:
            fixed = realign(src, dst, year)
    if fixed:
        print(
            f"TRI {year}: {fixed} rows with a stray tab realigned",
            file=sys.stderr,
            flush=True,
        )
    try:
        return aggregate(text, year, url, modified)
    finally:
        text.unlink(missing_ok=True)


# --- the engine's entry points ------------------------------------------------------------------------------


def to_bytes(table: pl.DataFrame) -> bytes:
    buf = io.BytesIO()
    table.select(COLUMNS).write_csv(buf)
    return buf.getvalue()


def from_bytes(body: bytes) -> pl.DataFrame:
    return pl.read_csv(io.BytesIO(body), schema=SCHEMA)


def previous_years(ctx: Any) -> dict[str, pl.DataFrame]:
    """year -> that year's rows in the published version (table/<year>.csv), if any."""
    out = {}
    for path, entry in ctx.previous_files().items():
        if match := re.fullmatch(r"table/(\d{4})\.csv", path):
            body = ctx.read_blob(entry["blob"])
            if body:
                out[match[1]] = from_bytes(body)
    return out


def collect(ctx: Any) -> dict[str, bytes]:
    previous = previous_years(ctx)
    raw: dict[str, bytes] = {}
    with tempfile.TemporaryDirectory(prefix="tri-") as tmp:
        workdir = Path(tmp)
        for year, url in sorted(
            year_links(ctx.get(PAGE).decode("utf-8", "replace")).items()
        ):
            modified = probe(url)
            kept = previous.get(str(year))
            if (
                kept is not None
                and kept["source_modified"].unique().to_list() == [modified]
                and kept["source_url"].unique().to_list() == [url]
            ):
                raw[str(year)] = to_bytes(kept)
                continue
            zip_path = workdir / f"{year}.zip"
            served = download(url, zip_path)
            try:
                raw[str(year)] = to_bytes(
                    read_zip(zip_path, str(year), url, served or modified, workdir)
                )
            finally:
                zip_path.unlink(missing_ok=True)
    return raw


def transform(raw: dict[str, bytes]) -> pl.DataFrame:
    return pl.concat([from_bytes(raw[year]) for year in sorted(raw)]).select(COLUMNS)
