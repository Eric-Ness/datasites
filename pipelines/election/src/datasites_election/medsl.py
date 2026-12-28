"""Shared helpers for MIT Election Data + Science Lab (MEDSL) files on Harvard Dataverse.

MEDSL publishes each dataset as a versioned Dataverse record (doi:10.7910/DVN/...). The contract's
attribution is the Dataverse citation, which names the version ("Harvard Dataverse, V8"). The files of
that version are committed in data/sources/medsl/, because Dataverse refuses automated clients (403 on
every API path since December 2026) and puts two of the three behind a guestbook form.

Each run asks DataCite, the registry Dataverse sends its DOI records to, for the latest version, and
stops with a clear error when MEDSL has published a new one. A person then downloads the new file,
updates its MD5 and the citation, and bumps the contract version.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import polars as pl

from datasites_core.contracts import repo_root

DATACITE = "https://api.datacite.org/dois"
CITED_VERSION = re.compile(r"Harvard Dataverse, V(\d+)(?:\.(\d+))?\b")


def cited_version(attribution: str) -> tuple[int, int]:
    """'..., Harvard Dataverse, V8, UNF:...' -> (8, 0)."""
    m = CITED_VERSION.search(attribution)
    if not m:
        raise ValueError(f"the attribution does not cite a Dataverse version ('Harvard Dataverse, V<n>'): {attribution!r}")
    return int(m.group(1)), int(m.group(2) or 0)


def check_version(ctx, doi: str) -> None:
    """The latest version DataCite lists for the DOI must be the version the contract cites."""
    record = ctx.get_json(f"{DATACITE}/{doi.removeprefix('doi:')}")
    listed = ((record.get("data") or {}).get("attributes") or {}).get("version")
    m = re.fullmatch(r"(\d+)(?:\.(\d+))?", str(listed or ""))
    if not m:
        raise RuntimeError(f"{doi}: DataCite lists no version number (got {listed!r})")
    found = (int(m.group(1)), int(m.group(2) or 0))
    cited = cited_version(ctx.contract.source.attribution)
    if found != cited:
        raise RuntimeError(
            f"{doi}: MEDSL has published V{found[0]}.{found[1]} but the contract cites V{cited[0]}.{cited[1]}. "
            "Review the new version, then update the file as data/sources/medsl/README.md describes."
        )


def cited_copy(ctx, doi: str, filename: str, md5: str) -> bytes:
    """The committed copy of `filename`, after checking that it is the cited version's file (`md5` is the
    checksum Dataverse published for it) and that the cited version is still the latest."""
    body = local_file(filename)
    if hashlib.md5(body).hexdigest() != md5:
        raise RuntimeError(
            f"{doi}: the copy in {local_dir()} doesn't match {filename} of the cited version (MD5 {md5}). "
            "Download it again, as data/sources/medsl/README.md describes."
        )
    check_version(ctx, doi)
    return body


def local_dir() -> Path:
    """Where the hand-downloaded MEDSL files live (data/sources/medsl/README.md says how to update them)."""
    return repo_root() / "data" / "sources" / "medsl"


def local_file(filename: str) -> bytes:
    """A MEDSL file that a person downloaded from Dataverse into the repository."""
    path = local_dir() / filename
    if not path.is_file():
        raise FileNotFoundError(f"{path} is missing: download it by hand, as data/sources/medsl/README.md describes")
    return path.read_bytes()


# --- parsing --------------------------------------------------------------------------------------


def require_columns(df: pl.DataFrame, expected: list[str], what: str) -> None:
    """MEDSL occasionally renames or adds columns between versions; fail loudly rather than misread."""
    if df.columns != expected:
        missing = [c for c in expected if c not in df.columns]
        extra = [c for c in df.columns if c not in expected]
        raise ValueError(f"{what}: columns changed (missing {missing}, unexpected {extra}); got {df.columns}")


def require_values(df: pl.DataFrame, column: str, allowed: set[str], what: str) -> None:
    seen = set(df[column].drop_nulls().unique().to_list())
    unknown = sorted(seen - allowed)
    if unknown:
        raise ValueError(f"{what}: unexpected {column} values {unknown[:10]}")


def flag(column: str) -> pl.Expr:
    """MEDSL's 'True'/'False' (any case) as a boolean. Check the values with require_values first."""
    return pl.col(column).str.to_lowercase() == "true"


def whole_number(column: str, what: str, df: pl.DataFrame) -> pl.Expr:
    """MEDSL writes counts as floats ('7310.0'). Returns them as Int64 after checking each is whole."""
    values = df[column].cast(pl.Float64, strict=False)
    bad = df.filter(values.is_null() & df[column].is_not_null())[column]
    if len(bad):
        raise ValueError(f"{what}: {column} has non-numeric values {bad.unique().to_list()[:5]}")
    fractional = values.drop_nulls().filter(values.drop_nulls() != values.drop_nulls().round(0))
    if len(fractional):
        raise ValueError(f"{what}: {column} has fractional counts {fractional.to_list()[:5]}")
    return pl.col(column).cast(pl.Float64).cast(pl.Int64)


def version_date(df: pl.DataFrame, column: str, what: str) -> pl.Expr:
    """MEDSL's version stamp, which is the date the file was finalized, as YYYY-MM-DD.

    Older rows use YYYYMMDD ('20210114'); rows added in 2025 use M/D/YY ('11/20/25')."""
    parsed = pl.coalesce(
        pl.col(column).str.strptime(pl.Date, "%Y%m%d", strict=False),
        pl.col(column).str.strptime(pl.Date, "%m/%d/%y", strict=False),
    )
    bad = df.filter(df.select(parsed.is_null()).to_series() & df[column].is_not_null())[column]
    if len(bad):
        raise ValueError(f"{what}: unrecognized {column} values {bad.unique().to_list()[:5]}")
    return parsed.dt.strftime("%Y-%m-%d")
