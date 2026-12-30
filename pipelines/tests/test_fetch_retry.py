"""The engine's retry policy: Retry-After is honored exactly and never compounds into the backoff."""

from datetime import datetime, timezone

import httpx
import pytest

from datasites_core import fetch


def _answers(monkeypatch, responses):
    """Make httpx.get answer with these (status, headers) in turn; returns the recorded waits."""
    waits, queue = [], list(responses)
    monkeypatch.setattr(fetch.time, "sleep", waits.append)

    def fake_get(url, **_kwargs):
        status, extra = queue.pop(0)
        return httpx.Response(status, headers=extra, content=b"ok", request=httpx.Request("GET", url))

    monkeypatch.setattr(fetch.httpx, "get", fake_get)
    return waits


def test_retry_after_is_waited_exactly_and_does_not_escalate(monkeypatch):
    waits = _answers(monkeypatch, [(429, {"Retry-After": "806"}), (429, {"Retry-After": "40"}), (200, {})])
    assert fetch.request("https://api.example.test/x").content == b"ok"
    assert waits == [806, 40]  # was 806 then 2,418: the old loop tripled after every Retry-After


def test_backoff_without_retry_after_triples_and_is_capped(monkeypatch):
    waits = _answers(monkeypatch, [(503, {})] * 6 + [(200, {})])
    fetch.request("https://api.example.test/x", retries=6)
    assert waits == [2.0, 6.0, 18.0, 54.0, 162.0, fetch.BACKOFF_MAX]


def test_a_retry_after_between_server_errors_leaves_the_backoff_alone(monkeypatch):
    waits = _answers(monkeypatch, [(503, {}), (429, {"Retry-After": "30"}), (503, {}), (200, {})])
    fetch.request("https://api.example.test/x")
    assert waits == [2.0, 30, 18.0]


def test_a_long_retry_after_is_capped(monkeypatch):
    waits = _answers(monkeypatch, [(429, {"Retry-After": "7200"}), (200, {})])
    fetch.request("https://api.example.test/x")
    assert waits == [fetch.MAX_WAIT]


def test_gives_up_after_the_last_retry_and_never_retries_client_errors(monkeypatch):
    waits = _answers(monkeypatch, [(429, {"Retry-After": "1"})] * 4)
    with pytest.raises(httpx.HTTPStatusError):
        fetch.request("https://api.example.test/x", retries=3)
    assert len(waits) == 3
    waits = _answers(monkeypatch, [(404, {})])
    with pytest.raises(httpx.HTTPStatusError):
        fetch.request("https://api.example.test/x")
    assert waits == []


def test_a_final_answer_is_raised_at_once_and_others_still_retry(monkeypatch):
    """The House Clerk says "no such vote" with a 500: retrying it for four minutes can't change it."""
    ctx = fetch.CollectContext(contract=None, now=None)
    waits = _answers(monkeypatch, [(500, {})])
    with pytest.raises(httpx.HTTPStatusError):
        ctx.get("https://api.example.test/x", final=lambda res: res.content == b"ok")
    assert waits == []
    waits = _answers(monkeypatch, [(500, {}), (200, {})])
    assert ctx.get("https://api.example.test/x", final=lambda res: res.content == b"other") == b"ok"
    assert waits == [2.0]


def test_retry_after_accepts_seconds_and_http_dates():
    now = datetime(2026, 10, 24, 12, 0, 0, tzinfo=timezone.utc)
    assert fetch.retry_after_seconds("120", now) == 120
    assert fetch.retry_after_seconds("Sat, 24 Oct 2026 12:02:30 GMT", now) == 150
    assert fetch.retry_after_seconds("Sat, 24 Oct 2026 11:00:00 GMT", now) == 0  # already past
    assert fetch.retry_after_seconds("soon", now) is None
    assert fetch.retry_after_seconds(None, now) is None


def test_rides_out_a_short_outage_with_the_default_retries(monkeypatch):
    """FIRMS dropped out for a few minutes on 2026-10-25; the old 3 retries (26 s of waiting) failed the run."""
    waits, calls = [], []
    monkeypatch.setattr(fetch.time, "sleep", waits.append)

    def flaky_get(url, **kwargs):
        calls.append(kwargs["timeout"])
        if len(calls) <= 4:
            raise httpx.ConnectError("Network is unreachable")
        return httpx.Response(200, content=b"ok", request=httpx.Request("GET", url))

    monkeypatch.setattr(fetch.httpx, "get", flaky_get)
    assert fetch.request("https://firms.example.test/x").content == b"ok"
    assert waits == [2.0, 6.0, 18.0, 54.0]
    assert calls[0].connect == fetch.CONNECT_TIMEOUT and calls[0].read == 120  # fail fast connecting, read slowly


def test_a_client_error_after_a_timeout_is_chained_to_it(monkeypatch):
    """World Bank, 2026-11-14: two read timeouts, then a 400 for a URL that worked the day before and after."""
    from datasites_core import cli

    waits, queue = [], [httpx.ReadTimeout("slow"), httpx.ReadTimeout("slow"), 400]
    monkeypatch.setattr(fetch.time, "sleep", waits.append)

    def fake_get(url, **_kwargs):
        answer = queue.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(answer, request=httpx.Request("GET", url))

    monkeypatch.setattr(fetch.httpx, "get", fake_get)
    with pytest.raises(httpx.HTTPStatusError) as caught:
        fetch.request("https://api.example.test/x")
    assert waits == [2.0, 6.0]  # the 400 itself is not retried
    assert isinstance(caught.value.__cause__, httpx.ReadTimeout)
    assert cli.upstream_down(caught.value)


def test_a_client_error_after_a_server_error_is_chained_but_a_first_one_is_not(monkeypatch):
    from datasites_core import cli

    _answers(monkeypatch, [(503, {}), (400, {})])
    with pytest.raises(httpx.HTTPStatusError) as caught:
        fetch.request("https://api.example.test/x")
    assert cli.upstream_down(caught.value)
    _answers(monkeypatch, [(400, {})])
    with pytest.raises(httpx.HTTPStatusError) as caught:
        fetch.request("https://api.example.test/x")
    assert caught.value.__cause__ is None
    assert not cli.upstream_down(caught.value)  # a 400 out of the blue is our bug or a changed API: fail at once


def test_a_conditional_request_sends_what_it_knows_and_keeps_it_on_a_304(monkeypatch):
    sent = []
    queue = [
        httpx.Response(304),
        httpx.Response(
            200, content=b"new", headers={"etag": '"2"', "last-modified": "today"}
        ),
    ]

    def fake_get(url, headers, **_kwargs):
        sent.append(headers)
        res = queue.pop(0)
        res.request = httpx.Request("GET", url)
        return res

    monkeypatch.setattr(fetch.httpx, "get", fake_get)
    same = fetch.fetch("https://x.test/f", '"1"', "yesterday")
    assert same.not_modified and (same.body, same.etag, same.last_modified) == (
        None,
        '"1"',
        "yesterday",
    )
    assert (sent[0]["If-None-Match"], sent[0]["If-Modified-Since"]) == (
        '"1"',
        "yesterday",
    )
    new = fetch.fetch("https://x.test/f")
    assert not new.not_modified and (
        new.status,
        new.body,
        new.etag,
        new.last_modified,
    ) == (200, b"new", '"2"', "today")
    assert not {"If-None-Match", "If-Modified-Since"} & set(sent[1])


def test_a_date_without_a_timezone_is_read_as_utc():
    now = datetime(2026, 10, 1, 12, tzinfo=timezone.utc)
    assert fetch.retry_after_seconds("Thu, 01 Oct 2026 12:01:00 -0000", now) == 60


def test_a_context_without_a_store_or_a_published_version_has_nothing_to_read(
    contract, store
):
    from datasites_core.layout import manifest_key
    from datasites_core.store import put_json

    none = fetch.CollectContext(contract, None)
    assert (none.read_blob("ab"), none.archive_ledger("d"), none.previous_files()) == (
        None,
        [],
        {},
    )
    ctx = fetch.CollectContext(contract, None, store)
    assert (
        ctx.read_blob("ab" * 32),
        ctx.archive_ledger("d"),
        ctx.previous_files(),
    ) == (None, [], {})
    put_json(
        store, manifest_key(contract.site, contract.id), {"current": "2026-10-01.gone"}
    )
    assert ctx.previous_files() == {}


def test_a_context_reads_the_published_files_with_their_shards(contract, store):
    import hashlib

    from datasites_core.layout import blob_key, manifest_key, version_key
    from datasites_core.store import dumps, put_json

    body = dumps({"b.json": {"blob": "2"}})
    shard = hashlib.sha256(body).hexdigest()
    store.put(blob_key(shard), body, "application/json")
    put_json(store, manifest_key(contract.site, contract.id), {"current": "v"})
    put_json(
        store,
        version_key(contract.site, contract.id, "v"),
        {
            "files": {"a.json": {"blob": "1"}},
            "file_shards": {"0": shard, "1": "f" * 64},
        },
    )
    assert fetch.CollectContext(contract, None, store).previous_files() == {
        "a.json": {"blob": "1"},
        "b.json": {"blob": "2"},
    }
