"""ejscreen-block-groups: range reads of one member of an archive ZIP, and the three column layouts of EPA's CSVs.

Fixture ZIPs are built here: an "archive" holding an inner ZIP (stored, as on the Internet Archive) or a deflated CSV
(as 2017 is), served by a fake context that answers HTTP range requests from bytes.
"""

from __future__ import annotations

import io
import re
import zipfile

import httpx
import pytest

from datasites_core.contracts import load_contract
from datasites_core.validate import validate
from datasites_pollution import ejscreen


class RangeCtx:
    def __init__(self, files: dict[str, bytes], honor: bool = True):
        self.files, self.honor, self.requests = files, honor, 0

    def get(self, url, *, params=None, headers=None, timeout=120):
        self.requests += 1
        body = self.files[url]
        if not self.honor:
            return body
        a, b = re.match(r"bytes=(-?\d+)-?(\d*)", headers["Range"]).groups()
        a = int(a)
        return body[a:] if a < 0 else body[a : int(b) + 1 if b else None]


def _zip(members: dict[str, bytes], method=zipfile.ZIP_STORED) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", method) as z:
        z.writestr("readme.txt", "padding before the member")
        for name, body in members.items():
            z.writestr(name, body)
    return buf.getvalue()


def _absent(edition: int) -> set[str]:
    """Columns EPA's file for that edition does not have (as the probe of the real files found)."""
    if edition == 2024:
        return {"ej_cancer", "ej_respiratory"}
    if edition == 2023:
        return {"ej_no2", "ej_drinking_water"}
    return {"ej_toxic_air", "ej_no2", "ej_drinking_water"} | ({"ej_storage_tanks"} if edition < 2021 else set())


def _csv(edition: int, rows: list[dict[str, str]], bom: bool = False) -> bytes:
    cols = {o: c for o, c in ejscreen.source_columns(edition).items() if o not in _absent(edition)}
    header = ["OBJECTID", *cols.values(), "EXTRA"]
    lines = [",".join(header)]
    for i, row in enumerate(rows):
        lines.append(",".join([str(i + 1), *[row.get(o, "") for o in cols], "x"]))
    text = "\n".join(lines) + "\n"
    return (b"\xef\xbb\xbf" if bom else b"") + text.encode()


ROW = {"block_group": "010010201001", "state": "AL", "population": "676", "demographic_index": "27.1991395138",
       "ej_pm25": "43.1816682334", "ej_traffic": "None", "ej_wastewater": "32.7"}  # fmt: skip


@pytest.fixture(autouse=True)
def small(monkeypatch):
    monkeypatch.setattr(ejscreen, "MIN_ROWS", {e: 1 for e in ejscreen.ARCHIVE})


def test_reads_a_stored_inner_zip_by_range():
    inner = _zip({"EJSCREEN_V3.csv": _csv(2016, [ROW])}, zipfile.ZIP_DEFLATED)
    outer = _zip({"2016/EJ.csv.zip": inner})
    ctx = RangeCtx({"u": outer})
    assert ejscreen.read_member(ctx, "u", "2016/EJ.csv.zip") == inner
    assert ctx.requests == 4  # tail, central directory, local header, data


def test_reads_a_deflated_csv_by_range():
    body = _csv(2017, [ROW])
    outer = _zip({"2017/EJ.csv": body}, zipfile.ZIP_DEFLATED)
    assert ejscreen.read_member(RangeCtx({"u": outer}), "u", "2017/EJ.csv") == body


def test_a_corrupt_member_fails_its_crc():
    body = _csv(2017, [ROW])
    outer = bytearray(_zip({"2017/EJ.csv": body}))
    at = outer.index(b"010010201001", outer.index(b"2017/EJ.csv"))
    outer[at] = ord("9")
    with pytest.raises(ValueError, match="CRC-32"):
        ejscreen.read_member(RangeCtx({"u": bytes(outer)}), "u", "2017/EJ.csv")


def test_a_server_that_ignores_ranges_fails():
    outer = _zip({"2017/EJ.csv": _csv(2017, [ROW])})
    with pytest.raises(ValueError, match="range requests"):
        ejscreen.read_member(RangeCtx({"u": outer}, honor=False), "u", "2017/EJ.csv")


def test_missing_member_fails():
    with pytest.raises(ValueError, match="not in the archive"):
        ejscreen.read_member(RangeCtx({"u": _zip({"a.csv": b"x"})}), "u", "b.csv")


def test_layouts_map_to_one_schema():
    r2015 = dict(ROW, block_group="010479573004", ej_diesel="NA")
    out2015 = ejscreen.read_edition(2015, _zip({"EJSCREEN_20150505.csv": _csv(2015, [r2015])}))
    out2016 = ejscreen.read_edition(2016, _zip({"x.csv": _csv(2016, [ROW])}))
    out2024 = ejscreen.read_edition(2024, _zip({"x.csv": _csv(2024, [dict(ROW, ej_no2="45", ej_cancer="9")], bom=True)}))
    for out in (out2015, out2016, out2024):
        assert out.columns == ejscreen.COLUMNS
    a = out2015.row(0, named=True)
    assert a["edition"] == 2015 and a["block_group"] == "010479573004" and a["ej_diesel"] is None
    assert a["ej_storage_tanks"] is None  # not in 2015's layout
    b = out2016.row(0, named=True)
    assert b["population"] == 676 and b["demographic_index"] == 27.1991395138 and b["ej_traffic"] is None
    assert b["ej_wastewater"] == 32.7
    c = out2024.row(0, named=True)
    assert c["block_group"] == "010010201001" and c["ej_no2"] == 45 and c["ej_cancer"] is None  # 2024 has no cancer


def test_a_plain_csv_body_is_read():
    out = ejscreen.read_edition(2017, _csv(2017, [ROW]))
    assert out["block_group"].to_list() == ["010010201001"]


def test_repeated_block_groups_fail():
    with pytest.raises(ValueError, match="repeated"):
        ejscreen.read_edition(2016, _csv(2016, [ROW, ROW]))


def test_fractional_population_fails():
    with pytest.raises(ValueError, match="not whole"):
        ejscreen.read_edition(2016, _csv(2016, [dict(ROW, population="676.5")]))


def test_missing_columns_fail():
    body = b"ID,ST_ABBREV\n010010201001,AL\n"
    with pytest.raises(ValueError, match="columns are missing"):
        ejscreen.read_edition(2016, body)


def test_transform_needs_every_edition_and_passes_the_contract():
    raw = {str(e): _csv(e, [dict(ROW, block_group=f"0100102010{e % 100:02d}")]) for e in ejscreen.ARCHIVE}
    out = ejscreen.transform(raw)
    assert len(out) == 10 and out["edition"].to_list() == sorted(ejscreen.ARCHIVE)
    report = validate(load_contract("pollutiondata/ejscreen-block-groups"), out, None)
    assert [e for e in report.errors if "rows" not in e] == []
    del raw["2019"]
    with pytest.raises(ValueError, match="editions"):
        ejscreen.transform(raw)


def test_collect_reads_every_edition():
    files = {url: _zip({member: _csv(int(e), [ROW])}) for e, (url, member) in ejscreen.ARCHIVE.items()}
    out = ejscreen.collect(RangeCtx(files))
    assert sorted(out) == [str(e) for e in ejscreen.ARCHIVE]


def _as_big_zip64(outer: bytes) -> bytes:
    """Python keeps the real 32-bit offset in the plain end record when it fits; a multi-GB archive has 0xFFFFFFFF
    there, which sends readers to the zip64 record. Write that, as the real archives have it."""
    b = bytearray(outer)
    at = b.rfind(b"PK\x05\x06")
    b[at + 16 : at + 20] = b"\xff\xff\xff\xff"
    return bytes(b)


def test_reads_a_zip64_archive(monkeypatch):
    # The 2022-2024 archives are zip64. Lowering zipfile's limit makes it write zip64 offsets in the central
    # directory and a zip64 end record for a small fixture, so both zip64 branches of the reader run.
    monkeypatch.setattr(zipfile, "ZIP64_LIMIT", 64)
    inner = _zip({"EJSCREEN_2024.csv": _csv(2024, [ROW])}, zipfile.ZIP_DEFLATED)
    outer = _as_big_zip64(_zip({"2024/EJ.csv.zip": inner}))
    monkeypatch.undo()
    assert b"PK\x06\x06" in outer and b"PK\x06\x07" in outer
    ctx = RangeCtx({"u": outer})
    assert ejscreen.read_member(ctx, "u", "2024/EJ.csv.zip") == inner
    assert ctx.requests == 5  # tail, zip64 end record, central directory, local header, data


def test_zip64_without_a_locator_fails(monkeypatch):
    monkeypatch.setattr(zipfile, "ZIP64_LIMIT", 64)
    outer = bytearray(_as_big_zip64(_zip({"2024/EJ.csv": _csv(2024, [ROW])})))
    monkeypatch.undo()
    at = outer.rfind(b"PK\x06\x07")
    outer[at : at + 4] = b"XXXX"
    with pytest.raises(ValueError, match="zip64"):
        ejscreen.read_member(RangeCtx({"u": bytes(outer)}), "u", "2024/EJ.csv")


class FlakyCtx(RangeCtx):
    """Answers 404 for the first `fails` requests, like the archive node on 2026-12-04."""

    def __init__(self, files, fails):
        super().__init__(files)
        self.fails = fails

    def get(self, url, *, params=None, headers=None, timeout=120):
        if self.fails:
            self.fails -= 1
            request = httpx.Request("GET", url)
            raise httpx.HTTPStatusError("404", request=request, response=httpx.Response(404, request=request))
        return super().get(url, headers=headers)


def test_a_member_is_tried_again_after_a_transient_404():
    body = _csv(2017, [ROW])
    waits = []
    ctx = FlakyCtx({"u": _zip({"2017/EJ.csv": body})}, fails=2)
    assert ejscreen.read_member_patiently(ctx, "u", "2017/EJ.csv", sleep=waits.append) == body
    assert waits == list(ejscreen.MEMBER_WAITS[:2])


def test_tries_run_out():
    waits = []
    ctx = FlakyCtx({"u": _zip({"2017/EJ.csv": _csv(2017, [ROW])})}, fails=10)
    with pytest.raises(httpx.HTTPStatusError):
        ejscreen.read_member_patiently(ctx, "u", "2017/EJ.csv", sleep=waits.append)
    assert waits == list(ejscreen.MEMBER_WAITS)


def test_a_missing_member_is_not_retried():
    waits = []
    with pytest.raises(ValueError, match="not in the archive"):
        ejscreen.read_member_patiently(RangeCtx({"u": _zip({"a.csv": b"x"})}), "u", "b.csv", sleep=waits.append)
    assert waits == []


def test_damaged_archives_fail():
    good = _zip({"2017/EJ.csv": _csv(2017, [ROW])})

    def read(outer):
        return ejscreen.read_member(RangeCtx({"u": bytes(outer)}), "u", "2017/EJ.csv")

    assert read(good)
    with pytest.raises(ValueError, match="no end of central directory"):
        read(good.replace(b"PK\x05\x06", b"XXXX"))
    with pytest.raises(ValueError, match="no local header"):
        at = (
            good.index(b"2017/EJ.csv") - 30
        )  # a local header is 30 bytes and then the name
        read(good[:at] + b"XXXX" + good[at + 4 :])
    method = bytearray(good)
    at = (
        method.rindex(b"2017/EJ.csv") - 46 + 10
    )  # the central directory's copy: 46 bytes, the method at 10
    method[at : at + 2] = b"\x0c\x00"  # bzip2, which the reader doesn't handle
    with pytest.raises(ValueError, match="compression method 12"):
        read(method)


def test_a_zip_with_two_csvs_fails():
    with pytest.raises(ValueError, match="expected one CSV"):
        ejscreen._csv_bytes(_zip({"a.csv": b"x", "b.csv": b"y"}))
