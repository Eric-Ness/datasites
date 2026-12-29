"""mortgage-lending's own downloader: which answers mean "not out yet", which are retried and which stop the run."""

from __future__ import annotations

from datetime import datetime, timezone

import httpx
import pytest

from datasites_housing import hmda_lending as hmda

URL = "https://files.example/2024.zip"


def answer(status: int, **kwargs) -> httpx.Response:
    return httpx.Response(status, request=httpx.Request("GET", URL), **kwargs)


def serve_probe(monkeypatch, res: httpx.Response) -> list[dict]:
    sent = []

    def request(url, headers, timeout):
        sent.append(headers)
        res.raise_for_status()
        return res

    monkeypatch.setattr(hmda.fetch, "request", request)
    return sent


def test_probe_asks_for_one_byte_and_returns_the_etag(monkeypatch):
    sent = serve_probe(monkeypatch, answer(206, headers={"etag": '"v1"'}))
    assert hmda.probe(URL) == '"v1"' and sent == [{"Range": "bytes=0-0"}]


@pytest.mark.parametrize("status", [403, 404])
def test_a_snapshot_that_is_not_out_is_not_an_error(monkeypatch, status):
    serve_probe(monkeypatch, answer(status))
    assert hmda.probe(URL) is None


def test_other_answers_and_a_missing_etag_stop_the_run(monkeypatch):
    serve_probe(monkeypatch, answer(500))
    with pytest.raises(httpx.HTTPStatusError):
        hmda.probe(URL)
    serve_probe(monkeypatch, answer(206))
    with pytest.raises(RuntimeError, match="no ETag"):
        hmda.probe(URL)


def serve_download(monkeypatch, answers: list) -> None:
    def handler(request):
        item = answers.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(hmda.httpx, "stream", client.stream)


def test_download_retries_server_errors_and_dropped_connections(monkeypatch, tmp_path):
    answers = [
        httpx.Response(503),
        httpx.ConnectError("dropped"),
        httpx.Response(200, content=b"zip", headers={"etag": '"v2"'}),
    ]
    serve_download(monkeypatch, answers)
    assert hmda.download(URL, tmp_path / "f.zip") == '"v2"'
    assert (tmp_path / "f.zip").read_bytes() == b"zip" and answers == []


def test_download_gives_up_at_once_on_a_refusal_and_after_its_attempts(
    monkeypatch, tmp_path
):
    answers = [httpx.Response(404), httpx.Response(200)]
    serve_download(monkeypatch, answers)
    with pytest.raises(RuntimeError, match="HTTPStatusError 404"):
        hmda.download(URL, tmp_path / "f.zip")
    assert len(answers) == 1
    serve_download(monkeypatch, [httpx.ConnectError("x"), httpx.ConnectError("x")])
    with pytest.raises(RuntimeError, match=r"download failed \(ConnectError\)"):
        hmda.download(URL, tmp_path / "f.zip", attempts=2)


def test_a_run_that_finds_no_snapshot_at_all_fails(monkeypatch):
    class Context:
        now = datetime(hmda.FIRST_YEAR, 6, 1, tzinfo=timezone.utc)

        def previous_files(self):
            return {}

    monkeypatch.setattr(hmda, "probe", lambda url: None)
    with pytest.raises(RuntimeError, match="no HMDA snapshot found"):
        hmda.collect(Context())
