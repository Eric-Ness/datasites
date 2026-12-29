"""toxic-releases' own downloader: what a year's file is recognised by, what is retried and what stops the run."""

from __future__ import annotations

import httpx
import pytest

from datasites_pollution import tri

URL = "https://files.example/us_2024.zip"


def test_probe_asks_for_one_byte_and_needs_a_date(monkeypatch):
    sent = []
    headers = {"last-modified": "Mon, 05 Oct 2026 10:00:00 GMT"}

    def request(url, headers=None, timeout=None):
        sent.append(headers)
        return httpx.Response(206, headers=answers.pop())

    answers = [{}, headers]
    monkeypatch.setattr(tri.fetch, "request", request)
    assert tri.probe(URL) == headers["last-modified"] and sent == [
        {"Range": "bytes=0-0"}
    ]
    with pytest.raises(RuntimeError, match="no Last-Modified"):
        tri.probe(URL)


@pytest.fixture
def serve(monkeypatch):
    waits: list[int] = []
    monkeypatch.setattr(tri.time, "sleep", waits.append)

    def use(answers):
        def handler(request):
            item = answers.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

        monkeypatch.setattr(
            tri.httpx,
            "stream",
            httpx.Client(transport=httpx.MockTransport(handler)).stream,
        )
        return waits

    return use


def test_download_waits_longer_after_each_failure(serve, tmp_path):
    waits = serve(
        [
            httpx.Response(503),
            httpx.ConnectError("dropped"),
            httpx.Response(200, content=b"zip", headers={"last-modified": "today"}),
        ]
    )
    assert tri.download(URL, tmp_path / "f.zip") == "today"
    assert (tmp_path / "f.zip").read_bytes() == b"zip" and waits == [10, 20]


def test_download_gives_up_at_once_on_a_refusal_and_after_its_attempts(serve, tmp_path):
    waits = serve([httpx.Response(404)])
    with pytest.raises(RuntimeError, match="HTTPStatusError 404"):
        tri.download(URL, tmp_path / "f.zip")
    assert waits == []
    serve([httpx.ConnectError("x"), httpx.ConnectError("x")])
    with pytest.raises(RuntimeError, match=r"download failed \(ConnectError\)"):
        tri.download(URL, tmp_path / "f.zip", attempts=2)
    assert waits == [10]
