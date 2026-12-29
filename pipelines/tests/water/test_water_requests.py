"""The USGS request layer: URL-sized id batches, and retries that honor Retry-After exactly."""

from datetime import date

import httpx
import pytest

from datasites_water import usgs
from water_helpers import FakeCtx


def test_id_batches_respect_the_url_budget():
    ids = ["USGS-01646500"] * 500 + ["USGS-385106106571000"] * 300
    batches = usgs.id_batches(ids)
    assert [site for batch in batches for site in batch] == ids
    assert all(len(",".join(batch)) <= usgs.ID_BATCH_CHARS for batch in batches)
    assert len(batches) == 3


def _answers(monkeypatch, responses):
    """Make usgs.request answer with these (status, headers) in turn; returns the recorded waits."""
    waits, queue = [], list(responses)
    monkeypatch.setattr(usgs.time, "sleep", waits.append)

    def fake_request(url, *, params=None, headers=None, retries=3, timeout=120):
        assert retries == 0  # the engine's own retry loop is bypassed
        status, extra = queue.pop(0)
        res = httpx.Response(status, headers=extra, content=b"x,y,id\n", request=httpx.Request("GET", url))
        res.raise_for_status()
        return res

    monkeypatch.setattr(usgs, "request", fake_request)
    return waits


def test_rate_limited_requests_wait_exactly_as_long_as_asked(monkeypatch):
    waits = _answers(monkeypatch, [(429, {"Retry-After": "806"}), (429, {"Retry-After": "40"}), (200, {})])
    ctx = FakeCtx()
    assert usgs.get_csv(ctx, "daily", {}) == b"x,y,id\n"
    assert waits == [806, 40]  # no tripling between rate-limited answers
    assert ctx.requests == 3


def test_server_errors_back_off_and_a_long_retry_after_is_capped(monkeypatch):
    waits = _answers(monkeypatch, [(503, {}), (502, {}), (429, {"Retry-After": "7200"}), (200, {})])
    usgs.get_csv(FakeCtx(), "daily", {})
    assert waits == [5.0, 15.0, usgs.MAX_WAIT]


def test_retries_give_up_and_client_errors_are_not_retried(monkeypatch):
    waits = _answers(monkeypatch, [(429, {"Retry-After": "1"})] * usgs.ATTEMPTS)
    with pytest.raises(httpx.HTTPStatusError):
        usgs.get_csv(FakeCtx(), "daily", {})
    assert len(waits) == usgs.ATTEMPTS - 1
    waits = _answers(monkeypatch, [(400, {})])
    with pytest.raises(httpx.HTTPStatusError):
        usgs.get_csv(FakeCtx(), "daily", {})
    assert waits == []


def test_dropped_connections_back_off_and_then_give_up(monkeypatch):
    waits = []
    monkeypatch.setattr(usgs.time, "sleep", waits.append)

    def dropped(url, **_):
        raise httpx.ConnectError("dropped")

    monkeypatch.setattr(usgs, "request", dropped)
    ctx = FakeCtx()
    with pytest.raises(httpx.ConnectError):
        usgs.get_csv(ctx, "daily", {})
    assert (
        waits[:3] == [5.0, 15.0, 45.0]
        and len(waits) == usgs.ATTEMPTS - 1
        and ctx.requests == usgs.ATTEMPTS
    )


def test_answers_with_missing_columns_are_refused():
    with pytest.raises(ValueError, match="missing columns \\['b'\\]"):
        usgs.read_csv(b"a\n1\n", ["a", "b"])


@pytest.mark.parametrize(
    "site, limit, message",
    [
        ("XX-1", 10, "no USGS daily discharge series"),
        ("USGS-01646500", 1, "a full page"),
    ],
)
def test_an_empty_or_cut_off_series_list_is_an_error(monkeypatch, site, limit, message):
    row = {c: "" for c in usgs.SERIES_COLUMNS} | {"monitoring_location_id": site}
    body = ",".join(row) + "\n" + ",".join(row.values()) + "\n"
    monkeypatch.setattr(usgs, "get", lambda ctx, url, params: body.encode())
    monkeypatch.setattr(usgs, "PAGE_LIMIT", limit)
    with pytest.raises(RuntimeError, match=message):
        usgs.collect_gages(FakeCtx(), date(2025, 9, 20))
