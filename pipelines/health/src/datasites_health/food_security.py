"""Household food security in the US: USDA ERS's published national rates, and state rates derived from the Census
Bureau's Current Population Survey Food Security Supplement (December 2010-2024) the way ERS derives them.

USDA ended the annual food security report and the supplement after December 2024 (unconfirmed: search excerpts only).

Derivation, checked against what ERS published:
- One record per household (HRHHID + HRHHID2) that completed the supplement (HRSUPINT = 1) and has a 12-month food
  security status (HRFS12M1 1 food secure, 2 low, 3 very low; -9 no valid answers is left out, as ERS does).
- Prevalence is the share of the full-sample household weight of the replicate file (r0): food insecure = low + very
  low. It equals the public file's HHSUPWGT in 2011-2024. In 2010 the two differ (the public file was reissued in
  September 2011, the replicate file is from April 2011); r0 gives ERS's published 14.5 and 5.4 percent, HHSUPWGT 14.6
  and 5.4, so r0 is used throughout.
- Three-year state rates pool the households of the three Decembers, ERS's method for its state table.
- The 90 percent margin of error is 1.645 standard errors from the 160 replicate weights of each year's replicate file
  (joined on QSTNUM): variance = 4/160 x sum of squared differences from the full-sample estimate.
- Pooled 2022-2024, every state's rates, margins of error, interview counts and household totals equal ERS's
  mapdata.xlsx to every published digit; national single-year rates equal ERS's trends.xlsx after rounding to 0.1
  (2021 very low food security and 2023 food insecurity sit within 0.001 of the rounding boundary).

Field positions (1-based, inclusive) come from each year's technical documentation (cpsdecYY.pdf, attachment 7) and
are confirmed by those matches. QSTNUM's position is the same in every year and was found by matching the replicate
files' keys.
"""

from __future__ import annotations

import io
import zipfile

import polars as pl

from datasites_core import geo

YEARS = list(range(2010, 2025))
CENSUS = "https://www2.census.gov/programs-surveys/cps/datasets"
PUB = {y: f"{CENSUS}/{y}/supp/dec{y % 100:02d}pub.zip" for y in YEARS}
REP = {y: f"{CENSUS}/{y}/supp/dec{y % 100:02d}hhrep.zip" for y in YEARS}
TRENDS = "https://www.ers.usda.gov/media/6990/trends.xlsx"

# (HHSUPWGT, HRSUPINT, HRFS12M1) positions by year
LAYOUT = {
    2010: ((1157, 1166), (1167, 1168), (1173, 1174)),
    **{y: ((1147, 1156), (1167, 1168), (1173, 1174)) for y in range(2011, 2017)},
    **{y: ((1197, 1206), (1217, 1218), (1223, 1224)) for y in range(2017, 2021)},
    **{y: ((1195, 1204), (1215, 1216), (1221, 1222)) for y in range(2021, 2025)},
}
HRHHID, HRHHID2, GESTFIPS, QSTNUM = (1, 15), (71, 75), (93, 94), (815, 819)
REPLICATES = 160
Z90 = 1.645
WEIGHT_SCALE = 10_000  # household weights have four implied decimals
REISSUED_WEIGHTS = {2010}  # years whose public-file HHSUPWGT differs from the replicate file's full-sample weight
MIN_HOUSEHOLDS = 25_000  # supplement households with a status in a year; 27,000-41,000 in 2010-2024


def unzip_one(body: bytes) -> bytes:
    with zipfile.ZipFile(io.BytesIO(body)) as z:
        names = [n for n in z.namelist() if not n.endswith("/")]
        if len(names) != 1:
            raise ValueError(f"expected one file in the ZIP, found {names}")
        return z.read(names[0])


def _lines(data: bytes) -> pl.DataFrame:
    return pl.DataFrame({"line": data.decode("latin-1").split("\n")}).with_columns(pl.col("line").str.strip_chars_end("\r"))


def _field(span: tuple[int, int]) -> pl.Expr:
    start, end = span
    return pl.col("line").str.slice(start - 1, end - start + 1).str.strip_chars()


def households(year: int, pub: bytes) -> pl.DataFrame:
    """Supplement households with a 12-month food security status: state, status, weight and QSTNUM."""
    weight, supint, status = LAYOUT[year]
    df = _lines(unzip_one(pub)).filter(pl.col("line").str.len_chars() >= status[1])
    df = df.select(
        (_field(HRHHID) + "-" + _field(HRHHID2)).alias("household"),
        _field(GESTFIPS).str.zfill(2).alias("fips"),
        _field(supint).alias("supint"),
        _field(status).alias("status"),
        _field(weight).alias("weight"),
        _field(QSTNUM).alias("qstnum"),
    ).unique("household", keep="first", maintain_order=True)
    df = df.filter(pl.col("supint") == "1")
    codes = set(df["status"].unique())
    if not codes <= {"1", "2", "3", "-9"}:
        raise ValueError(f"food security {year}: unexpected HRFS12M1 codes {sorted(codes)}; is the layout right?")
    df = df.filter(pl.col("status") != "-9").with_columns(
        pl.col("weight").cast(pl.Int64, strict=True),
        pl.col("qstnum").cast(pl.Int64, strict=True),
        pl.col("status").cast(pl.Int8),
        pl.lit(year).alias("year"),
    )
    if len(df) < MIN_HOUSEHOLDS or df["qstnum"].n_unique() != len(df):
        raise ValueError(f"food security {year}: {len(df)} households, or QSTNUM repeats; is the layout right?")
    return df


def replicates(year: int, rep: bytes) -> pl.DataFrame:
    """QSTNUM and the full-sample (r0) and 160 replicate household weights."""
    df = _lines(unzip_one(rep)).filter(pl.col("line").str.len_chars() > 100)
    lengths = set(df["line"].str.len_chars().unique())
    width = {1456: 9, 1617: 10}.get(max(lengths))
    if width is None or len(lengths) != 1:
        raise ValueError(f"replicate weights {year}: record lengths {sorted(lengths)}, expected 1456 or 1617")
    return df.select(
        pl.col("line").str.slice(0, 5).str.strip_chars().cast(pl.Int64).alias("qstnum"),
        *[
            pl.col("line").str.slice(7 + i * width, width).str.strip_chars().cast(pl.Float64).alias(f"r{i}")
            for i in range(REPLICATES + 1)
        ],
    )


def year_frame(year: int, pub: bytes, rep: bytes) -> pl.DataFrame:
    hh = households(year, pub)
    joined = hh.join(replicates(year, rep), on="qstnum", how="left")
    if joined["r0"].null_count():
        raise ValueError(f"food security {year}: {joined['r0'].null_count()} households have no replicate weights")
    states = {loc["fips"]: loc["id"] for loc in geo.load().values() if loc["level"] == "us-state"}
    unknown = sorted(set(joined["fips"]) - set(states))
    if unknown:
        raise ValueError(f"food security {year}: unknown state codes {unknown}")
    return joined.with_columns(pl.col("fips").replace_strict(states).alias("location"))


def estimates(frame: pl.DataFrame, by: str) -> pl.DataFrame:
    """Prevalence and margin of error per group, from the full-sample weight and the replicate weights."""
    insecure = pl.col("status") >= 2
    very_low = pl.col("status") == 3
    agg = [
        pl.len().alias("interviewed"),
        pl.col("weight").sum().alias("weight"),
        pl.col("weight").filter(insecure).sum().alias("weight_insecure"),
        pl.col("year").n_unique().alias("years"),
    ]
    for i in range(REPLICATES + 1):
        r = pl.col(f"r{i}")
        agg += [r.sum().alias(f"t{i}"), r.filter(insecure).sum().alias(f"i{i}"), r.filter(very_low).sum().alias(f"v{i}")]
    g = frame.group_by(by).agg(agg)

    def moe(prefix: str) -> pl.Expr:
        full = pl.col(f"{prefix}0") / pl.col("t0") * 100
        squares = pl.sum_horizontal([(pl.col(f"{prefix}{i}") / pl.col(f"t{i}") * 100 - full) ** 2 for i in range(1, REPLICATES + 1)])
        return Z90 * (4 / REPLICATES * squares).sqrt()

    return g.select(
        by,
        "interviewed",
        (pl.col("t0") / WEIGHT_SCALE / pl.col("years")).alias("households"),
        (pl.col("i0") / pl.col("t0") * 100).alias("food_insecure"),
        moe("i").alias("food_insecure_moe"),
        (pl.col("v0") / pl.col("t0") * 100).alias("very_low"),
        moe("v").alias("very_low_moe"),
        # the public file's HHSUPWGT must give the same rate as the replicate file's full-sample weight
        ((pl.col("i0") / pl.col("t0") * 100) - (pl.col("weight_insecure") / pl.col("weight") * 100)).abs().alias("check"),
    )


def read_trends(body: bytes) -> pl.DataFrame:
    """ERS's national series: year, food insecurity and very low food security, percent of households."""
    df = pl.read_excel(io.BytesIO(body), has_header=False, infer_schema_length=0)
    rows = [r for r in df.iter_rows() if r[0] and str(r[0]).strip().isdigit()]
    if len(rows) < 24 or not str(df.row(0)[0]).startswith("Trends in the prevalence of food insecurity"):
        raise ValueError(f"ERS trends: unexpected layout ({len(rows)} year rows)")
    return pl.DataFrame(
        {
            "year": [int(r[0]) for r in rows],
            "food_insecure": [float(r[1]) for r in rows],
            "very_low": [float(r[2]) for r in rows],
        }
    )
