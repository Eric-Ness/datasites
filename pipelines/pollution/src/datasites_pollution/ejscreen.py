"""pollutiondata/ejscreen-block-groups: EPA EJScreen's EJ index percentiles by block group, every edition 2015-2024.

EPA took EJScreen offline in February 2025. The national block-group CSV of each annual edition survives in public
archives: the Internet Archive item fed-archive-epa-combined-2026 (2015-2018, 2020-2024) and Zenodo record 14767363
(2019, which the Internet Archive item lacks). Those archive ZIPs are 1-6 GB, so collect() reads only the one member
it needs, with HTTP range requests, and checks it against the CRC-32 the archive's central directory records.

One row per block group and edition: population, the national percentile of the demographic index, and the national
percentile of each EJ index (the "D2" index: environmental indicator times the demographic index). Values are as EPA
published them; the full files, with raw indicators, state percentiles and supplemental indexes, are kept in the raw
archive.

Read with care:
- Editions are not comparable as a time series: EPA changed indicators, data years, block-group vintages (2020 census
  geography from the 2022 edition) and the demographic index (two factors to 2022; the 2023-2024 "DEMOGIDX_2" is the
  same two-factor idea with people of color renamed) between editions.
- Indicators exist only in some editions: cancer and respiratory risk 2015-2023, underground storage tanks from 2021,
  toxic releases to air (RSEI) from 2023, nitrogen dioxide and drinking water from 2024. The 2015 file calls its
  wastewater indicator "proximity.npdes" and later files "PWDIS"; whether the method changed is unconfirmed here (see
  EPA's technical documentation for each edition).
- The 2015 file has "NA" for diesel, cancer and respiratory in every block group, so those are null for 2015.
- From 2022 the files add American Samoa, Guam, the Northern Mariana Islands and the Virgin Islands, whose ids are
  7 or 10 digits (island and county subdivisions), not 12-digit block groups.
- 2015-2021 percentiles carry EPA's decimals; 2022-2024 are whole numbers.
"""

from __future__ import annotations

import io
import struct
import time
import zipfile
import zlib

import httpx
import polars as pl

IA = "https://archive.org/download/fed-archive-epa-combined-2026"
ARCHIVE = {
    2015: (f"{IA}/2015.zip", "2015/EJSCREEN_20150505.csv.zip"),
    2016: (f"{IA}/2016.zip", "2016/EJSCREEN_V3_USPR_090216_CSV.zip"),
    2017: (f"{IA}/2017.zip", "2017/EJSCREEN_2017_USPR_Public.csv"),
    2018: (f"{IA}/2018.zip", "2018/EJSCREEN_2018_USPR_csv.zip"),
    2019: ("https://zenodo.org/api/records/14767363/files/2019.zip/content", "2019/EJSCREEN_2019_USPR.csv.zip"),
    2020: (f"{IA}/2020.zip", "2020/EJSCREEN_2020_USPR.csv.zip"),
    2021: (f"{IA}/2021.zip", "2021/EJSCREEN_2021_USPR.csv.zip"),
    2022: (f"{IA}/2022.zip", "2022/EJSCREEN_2022_with_AS_CNMI_GU_VI.csv.zip"),
    2023: (f"{IA}/2023.zip", "2023/2.22_September_UseMe/EJSCREEN_2023_BG_with_AS_CNMI_GU_VI.csv.zip"),
    2024: (f"{IA}/2024.zip", "2024/2.32_August_UseMe/EJSCREEN_2024_BG_with_AS_CNMI_GU_VI.csv.zip"),
}  # fmt: skip
# output column -> EPA's indicator code from 2023 (earlier editions are mapped below)
INDICATORS = {
    "ej_pm25": "PM25", "ej_ozone": "OZONE", "ej_diesel": "DSLPM", "ej_cancer": "CANCER", "ej_respiratory": "RESP",
    "ej_toxic_air": "RSEI_AIR", "ej_traffic": "PTRAF", "ej_lead_paint": "LDPNT", "ej_superfund": "PNPL",
    "ej_rmp": "PRMP", "ej_hazardous_waste": "PTSDF", "ej_storage_tanks": "UST", "ej_wastewater": "PWDIS",
    "ej_no2": "NO2", "ej_drinking_water": "DWATER",
}  # fmt: skip
OLD_CODE = {"CANCER": "CANCR"}  # 2016-2022 abbreviation
R2015 = {"PM25": "pm", "OZONE": "o3", "DSLPM": "dpm", "CANCER": "cancer", "RESP": "resp", "PTRAF": "traffic.score",
         "LDPNT": "pctpre1960", "PNPL": "proximity.npl", "PRMP": "proximity.rmp", "PTSDF": "proximity.tsdf",
         "PWDIS": "proximity.npdes"}  # fmt: skip
COLUMNS = ["block_group", "edition", "state", "population", "demographic_index", *INDICATORS]
NULLS = ["", "NA", "None"]
MIN_ROWS = {2015: 215_000, **{y: 218_000 for y in range(2016, 2022)}, **{y: 240_000 for y in range(2022, 2025)}}


def source_columns(edition: int) -> dict[str, str]:
    """Output column -> EPA's column in that edition's national CSV (only columns the edition has)."""
    if edition == 2015:
        cols = {"block_group": "FIPS", "state": "ST", "population": "pop", "demographic_index": "pctile.VSI.eo"}
        return cols | {o: f"pctile.EJ.DISPARITY.{R2015[c]}.eo" for o, c in INDICATORS.items() if c in R2015}
    cols = {"block_group": "ID", "state": "ST_ABBREV", "population": "ACSTOTPOP"}
    if edition <= 2022:
        return cols | {"demographic_index": "P_VULEOPCT"} | {o: f"P_{OLD_CODE.get(c, c)}_D2" for o, c in INDICATORS.items()}
    return cols | {"demographic_index": "P_DEMOGIDX_2"} | {o: f"P_D2_{c}" for o, c in INDICATORS.items()}


# ---- reading one member of a remote ZIP with range requests ----------------------------------------------------


def _range(ctx, url: str, start: int, end: int | None = None) -> bytes:
    spec = f"bytes={start}-{'' if end is None else end}" if start >= 0 else f"bytes={start}"
    body = ctx.get(url, headers={"Range": spec}, timeout=1800)
    if end is not None and len(body) != end - start + 1:
        raise ValueError(f"EJScreen: {url} sent {len(body)} bytes for {spec}; the server must honor range requests")
    if start < 0 and len(body) > -start:  # a file shorter than the suffix comes whole
        raise ValueError(f"EJScreen: {url} sent {len(body)} bytes for {spec}; the server must honor range requests")
    return body


def _central_directory(ctx, url: str) -> bytes:
    tail = _range(ctx, url, -65536)
    at = tail.rfind(b"PK\x05\x06")
    if at < 0:
        raise ValueError(f"EJScreen: no end of central directory in {url}")
    size, offset = struct.unpack_from("<II", tail, at + 12)
    if offset == 0xFFFFFFFF or size == 0xFFFFFFFF:
        loc = tail.rfind(b"PK\x06\x07", 0, at)
        if loc < 0:
            raise ValueError(f"EJScreen: {url} needs zip64 but has no zip64 locator")
        (eocd64,) = struct.unpack_from("<Q", tail, loc + 8)
        record = _range(ctx, url, eocd64, eocd64 + 55)
        if record[:4] != b"PK\x06\x06":
            raise ValueError(f"EJScreen: no zip64 end of central directory in {url}")
        size, offset = struct.unpack_from("<QQ", record, 40)
    return _range(ctx, url, offset, offset + size - 1)


def _entry(directory: bytes, member: str) -> dict:
    at = 0
    while at < len(directory) and directory[at : at + 4] == b"PK\x01\x02":
        method, _t, _d, crc, csize, usize, nlen, xlen, clen = struct.unpack_from("<HHHIIIHHH", directory, at + 10)
        (offset,) = struct.unpack_from("<I", directory, at + 42)
        name = directory[at + 46 : at + 46 + nlen].decode("utf-8", "replace")
        if name == member:
            extra, q = directory[at + 46 + nlen : at + 46 + nlen + xlen], 0
            while q + 4 <= len(extra):
                tag, n = struct.unpack_from("<HH", extra, q)
                if tag == 1:  # zip64: only the fields that overflowed, in this order
                    values, p = [], q + 4
                    for v in (usize, csize, offset):
                        values.append(struct.unpack_from("<Q", extra, p)[0] if v == 0xFFFFFFFF else v)
                        p += 8 if v == 0xFFFFFFFF else 0
                    usize, csize, offset = values
                q += 4 + n
            return {"method": method, "crc": crc, "csize": csize, "usize": usize, "offset": offset}
        at += 46 + nlen + xlen + clen
    raise ValueError(f"EJScreen: {member} is not in the archive")


def read_member(ctx, url: str, member: str) -> bytes:
    """The member's uncompressed bytes, checked against the archive's CRC-32."""
    e = _entry(_central_directory(ctx, url), member)
    head = _range(ctx, url, e["offset"], e["offset"] + 29)
    if head[:4] != b"PK\x03\x04":
        raise ValueError(f"EJScreen: no local header for {member}")
    nlen, xlen = struct.unpack_from("<HH", head, 26)
    start = e["offset"] + 30 + nlen + xlen
    data = _range(ctx, url, start, start + e["csize"] - 1)
    if e["method"] == 8:
        data = zlib.decompress(data, -15)
    elif e["method"] != 0:
        raise ValueError(f"EJScreen: {member} uses compression method {e['method']}")
    if len(data) != e["usize"] or zlib.crc32(data) != e["crc"]:
        raise ValueError(f"EJScreen: {member} from {url} fails its CRC-32 or size check")
    return data


MEMBER_WAITS = (60, 300, 900)  # seconds before each new try of a whole member


def read_member_patiently(ctx, url: str, member: str, *, sleep=time.sleep) -> bytes:
    """read_member, tried again from the start after a pause when the archive fails mid-way.

    On 2026-12-04 an Internet Archive storage node timed out for minutes and then answered 404 for a file it had served
    an hour earlier (ingest-pollution run 47362791680); ctx.get retries timeouts but never a 404, so the whole member is
    tried again here.
    """
    for wait in (*MEMBER_WAITS, None):
        try:
            return read_member(ctx, url, member)
        except (httpx.HTTPError, ValueError) as err:
            transient = (
                err.response.status_code in (404, 408, 429, 500, 502, 503, 504)
                if isinstance(err, httpx.HTTPStatusError)
                else isinstance(err, httpx.HTTPError) or "range requests" in str(err) or "CRC-32" in str(err)
            )
            if wait is None or not transient:
                raise
            print(f"EJScreen: {member}: {type(err).__name__}: {err}; trying again in {wait} s", flush=True)
            sleep(wait)
    raise AssertionError("unreachable")


def collect(ctx) -> dict[str, bytes]:
    return {str(edition): read_member_patiently(ctx, url, member) for edition, (url, member) in ARCHIVE.items()}


# ---- transform -------------------------------------------------------------------------------------------------


def _csv_bytes(body: bytes) -> bytes:
    """The national CSV: the body itself, or the one CSV inside it when EPA zipped it."""
    if body[:2] != b"PK":
        return body
    with zipfile.ZipFile(io.BytesIO(body)) as z:
        names = [n for n in z.namelist() if n.lower().endswith(".csv")]
        if len(names) != 1:
            raise ValueError(f"EJScreen: expected one CSV, found {z.namelist()}")
        return z.read(names[0])


def read_edition(edition: int, body: bytes) -> pl.DataFrame:
    data = _csv_bytes(body)
    header = data[: data.index(b"\n")].decode("utf-8-sig").strip().replace('"', "").split(",")
    cols = {o: c for o, c in source_columns(edition).items() if c in header}
    required = {"block_group", "state", "population", "demographic_index"}
    if not required <= set(cols) or len(cols) < 13:
        raise ValueError(f"EJScreen {edition}: columns are missing, found {sorted(cols)}")
    df = pl.read_csv(
        io.BytesIO(data), columns=list(cols.values()), infer_schema=False, null_values=NULLS, encoding="utf8-lossy"
    ).rename({c: o for o, c in cols.items()})
    numbers = [c for c in cols if c not in ("block_group", "state")]
    df = df.with_columns(
        pl.lit(edition).alias("edition"),
        pl.col("block_group").str.strip_chars(),
        pl.col("state").str.strip_chars(),
        *[pl.col(c).str.strip_chars().cast(pl.Float64, strict=True) for c in numbers],
    )
    pop = df["population"].drop_nulls()
    if (pop != pop.round()).any():
        raise ValueError(f"EJScreen {edition}: population is not whole")
    df = df.with_columns(pl.col("population").cast(pl.Int64))
    missing = [c for c in COLUMNS if c not in df.columns]
    df = df.with_columns([pl.lit(None, pl.Float64).alias(c) for c in missing]).select(COLUMNS)
    if len(df) < MIN_ROWS[edition] or df["block_group"].n_unique() != len(df) or df["block_group"].null_count():
        raise ValueError(f"EJScreen {edition}: {len(df)} rows, or block groups missing or repeated")
    return df


def transform(raw: dict[str, bytes]) -> pl.DataFrame:
    frames = [read_edition(int(edition), raw[edition]) for edition in sorted(raw)]
    if [int(e) for e in sorted(raw)] != list(ARCHIVE):
        raise ValueError(f"EJScreen: editions {sorted(raw)}, expected {list(ARCHIVE)}")
    return pl.concat(frames).with_columns(pl.col("edition").cast(pl.Int64)).sort("state", "block_group", "edition")
