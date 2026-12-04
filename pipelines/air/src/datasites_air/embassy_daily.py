"""airdata/embassy-daily: daily means of the hourly air monitors at US embassies and consulates (2008-).

Source: AirNow's EmbassyHistorical folder, one file per post, pollutant and year (<Post>_<PM2.5|OZONE|PM10>_<year>_YTD.csv):
  Site,Parameter,Date (LT),Year,Month,Day,Hour,NowCast Conc.,AQI,AQI Category,Raw Conc.,Conc. Unit,Duration,QC Name

How a daily value is built:
  - "Raw Conc." of rows whose QC Name is "Valid", as received. -999 is the missing code and appears on some "Valid" rows
    too, so it never counts. Small negative readings are instrument noise around zero and do count.
  - A stamp is the end of its hour: each year's file runs from 01:00 AM on 1 January to 12:00 AM on the next 1 January.
    So a row belongs to the date one hour before its stamp.
  - Stamps are local clock time with the source's own clock changes, so one stamp can carry two hours in a file. Both are
    kept. The same stamp in two files of one site is one hour: Nur-Sultan's 2018 folder repeats Astana's file.
  - The mean needs MIN_HOURS valid hours (75% of a day); below that it is null and the hour count says why.

The monthly (MTD) files are not used: they overlap the yearly ones, disagree with them in places, and 486 are filed under
another year. On 2026-12-02 they held 11,789 valid hours that no yearly file has.
"""

from __future__ import annotations

import io
import re
from collections.abc import Iterator

import polars as pl

BUCKET = "https://s3-us-west-1.amazonaws.com/files.airnowtech.org/"  # the bucket behind files.airnowtech.org
FILES = "https://files.airnowtech.org/"
PREFIX = "airnow/EmbassyHistorical/"
YEARLY = re.compile(r"^airnow/EmbassyHistorical/([^/]+)/(\d{4})/[^/]+_(PM2\.5|OZONE|PM10)_(\d{4})_YTD\.csv$")
HEADER = [
    "Site", "Parameter", "Date (LT)", "Year", "Month", "Day", "Hour", "NowCast Conc.", "AQI", "AQI Category", "Raw Conc.",
    "Conc. Unit", "Duration", "QC Name",
]  # fmt: skip
PARAMETERS = {"PM2.5 - Principal": ("pm25", "UG/M3"), "PM10 - Principal": ("pm10", "UG/M3"), "O3": ("ozone", "PPB")}
QC_NAMES = {"Valid", "Invalid", "Missing", "Suspect", "Insufficient Data"}
MISSING = -999.0
MIN_HOURS = 18
MAX_PAGES = 50


def list_keys(ctx) -> Iterator[str]:
    marker = ""
    for _ in range(MAX_PAGES):
        params = {"prefix": PREFIX, "marker": marker} if marker else {"prefix": PREFIX}
        body = ctx.get(BUCKET, params=params).decode("utf-8")
        keys = re.findall(r"<Key>([^<]+)</Key>", body)
        yield from keys
        if "<IsTruncated>true" not in body:
            return
        if not keys or keys[-1] <= marker:
            raise ValueError("the AirNow listing does not advance")
        marker = keys[-1]
    raise ValueError(f"the AirNow listing has more than {MAX_PAGES} pages")


def resources(ctx) -> dict[str, str]:
    out = {}
    for key in list_keys(ctx):
        if key.endswith("_YTD.csv"):
            if not YEARLY.match(key):
                raise ValueError(f"unexpected yearly file name {key}")
            out[key.removeprefix(PREFIX)] = FILES + key
    if not out:
        raise ValueError("no yearly embassy files in the AirNow listing")
    return out


def location_id(site: str) -> str:
    return "post-" + re.sub(r"[^a-z0-9]+", "-", site.lower().replace("'", "")).strip("-")


def read_file(name: str, body: bytes) -> pl.DataFrame:
    df = pl.read_csv(io.BytesIO(body), infer_schema=False, encoding="utf8")
    if df.columns != HEADER:
        raise ValueError(f"{name}: unexpected columns {df.columns}")
    units = {p: u for p, (_, u) in PARAMETERS.items()}
    expected = pl.col("Parameter").replace_strict(units, default=None)
    odd = df.filter(~((pl.col("Conc. Unit") == expected) & (pl.col("Duration") == "1 Hr") & pl.col("QC Name").is_in(list(QC_NAMES))).fill_null(False))
    if len(odd):
        raise ValueError(f"{name}: unexpected parameter, unit, duration or QC name: {odd.row(0)}")
    return df.select(
        pl.lit(name).alias("file"),
        pl.col("Site").alias("site"),
        pl.col("Parameter").replace_strict({p: s for p, (s, _) in PARAMETERS.items()}).alias("series"),
        pl.col("Date (LT)").str.to_datetime("%Y-%m-%d %I:%M %p", strict=True).alias("stamp"),
        pl.col("Raw Conc.").cast(pl.Float64, strict=True).alias("value"),
        (pl.col("QC Name") == "Valid").alias("valid"),
    )


def hours(raw: dict[str, bytes]) -> pl.DataFrame:
    """Every usable hour once: series, location, stamp, value."""
    table = pl.concat([read_file(name, raw[name]) for name in sorted(raw)])
    table = table.filter(pl.col("valid") & (pl.col("value") != MISSING) & pl.col("value").is_finite())
    # one file per stamp and site (the first by name); rows sharing a stamp inside that file are separate hours
    return table.filter(pl.col("file") == pl.col("file").min().over("series", "site", "stamp"))


def transform(raw: dict[str, bytes]) -> pl.DataFrame:
    table = hours(raw).with_columns(
        date=(pl.col("stamp") - pl.duration(hours=1)).dt.strftime("%Y-%m-%d"),
        location=pl.col("site").map_elements(location_id, return_dtype=pl.Utf8),
    )
    days = table.group_by("series", "location", "date").agg(
        pl.col("value").mean().alias("mean"),
        pl.col("value").max().alias("max_hour"),
        pl.len().cast(pl.Int64).alias("hours"),
    )
    return days.select(
        "series",
        "location",
        "date",
        pl.when(pl.col("hours") >= MIN_HOURS).then(pl.col("mean").round(2)).alias("mean"),
        "max_hour",
        "hours",
        pl.lit("derived").alias("status"),
    )
