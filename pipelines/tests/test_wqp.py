import io
import zipfile
from datetime import date

import httpx
import pytest

from datasites_core import acquire as a
from datasites_core import wqp


def zipped(rows):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("resultphyschem.csv", "OrganizationIdentifier,Comment\n" + "".join(f'X,"line {i}\nbreak"\n' for i in range(rows)))
    return out.getvalue()


def client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_windows_cover_every_day_once():
    spans = list(wqp.windows(date(2026, 12, 2)))
    assert spans[0][0] == wqp.FIRST and spans[-1][1] == date(2026, 12, 2)
    assert all((b[0] - a[1]).days == 1 for a, b in zip(spans, spans[1:]))
    (a1, b1), (a2, b2) = wqp.halves(date(2020, 1, 1), date(2020, 1, 2))
    assert (a1, b1, a2, b2) == (date(2020, 1, 1), date(2020, 1, 1), date(2020, 1, 2), date(2020, 1, 2))


def test_a_short_answer_is_not_kept(tmp_path):
    handler = lambda r: httpx.Response(200, content=zipped(2), headers={"total-result-count": "3"})  # noqa: E731
    with pytest.raises(ValueError, match="2 rows, the portal said 3"):
        wqp.fetch_window(client(handler), tmp_path, "10", date(2020, 1, 1), date(2020, 12, 31), sleep=lambda s: None)
    assert not list(tmp_path.glob("files/*/*"))


def test_a_truncated_zip_is_not_kept(tmp_path):
    handler = lambda r: httpx.Response(200, content=zipped(2)[:-30], headers={"total-result-count": "2"})  # noqa: E731
    with pytest.raises(ValueError, match="BadZipFile"):
        wqp.fetch_window(client(handler), tmp_path, "10", date(2020, 1, 1), date(2020, 12, 31), sleep=lambda s: None)


def test_big_windows_are_split_reruns_skip_and_the_gap_to_the_state_total_is_recorded(tmp_path, monkeypatch):
    monkeypatch.setattr(wqp, "SPLIT", 5)
    monkeypatch.setattr(wqp, "windows", lambda today: iter([(date(2020, 1, 1), date(2020, 1, 2))]))
    gets = []

    def handler(request):
        p = request.url.params
        if request.method == "HEAD":
            return httpx.Response(200, headers={"total-result-count": "9"})
        gets.append((p["startDateLo"], p["startDateHi"]))
        n = 8 if p["startDateLo"] != p["startDateHi"] else 4
        return httpx.Response(200, content=zipped(n), headers={"total-result-count": str(n)})

    def go():
        return wqp.run_state(client(handler), tmp_path, "10", date(2026, 12, 2), refresh_days=0, min_free_gb=0, pause=0, sleep=lambda s: None)

    assert go() and len(gets) == 3
    assert go() and len(gets) == 3  # nothing fetched again
    assert [r["rows"] for r in a.read_ledger(tmp_path)] == [4, 4]
    assert '"difference": 1' in (tmp_path / "totals.jsonl").read_text()


def stations_zip(rows):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("station.csv", "MonitoringLocationIdentifier,MonitoringLocationName\n" + "".join(f'S-{i},"a\nb"\n' for i in range(rows)))
    return out.getvalue()


def test_a_station_list_is_kept_only_with_the_announced_count(tmp_path):
    seen = []

    def handler(request):
        seen.append(str(request.url))
        n = 3 if len(seen) > 1 else 2
        return httpx.Response(200, content=stations_zip(n), headers={"total-site-count": "3"})

    row = wqp.fetch_stations(client(handler), tmp_path, "44", sleep=lambda s: None)
    assert len(seen) == 2 and "Station/search?statecode=US:44" in seen[0]  # the short first answer was retried
    assert row["rows"] == 3 and (tmp_path / "files" / row["sha256"] / "wqp-stations-44.zip").exists()
