import hashlib
import json

import httpx
import pytest

from datasites_core import acquire as a

URL = "https://source.test/file.csv"


def client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)


def go(handler, tmp_path, known=None, **source):
    known = {} if known is None else known
    return a.acquire(client(handler), tmp_path, a.Source(URL, "file.csv", **source), known, sleep=lambda s: None), known


def test_a_rewritten_file_is_kept_beside_the_old_one_and_an_unchanged_one_costs_a_304(tmp_path):
    body = {"v": b"one"}

    def handler(request):
        etag = f'"{body["v"].decode()}"'
        if request.headers.get("if-none-match") == etag:
            return httpx.Response(304)
        return httpx.Response(200, content=body["v"], headers={"etag": etag})

    outcome, known = go(handler, tmp_path)
    assert outcome == "new"
    assert go(handler, tmp_path, known)[0] == "unchanged"
    body["v"] = b"two"
    assert go(handler, tmp_path, known)[0] == "new"
    rows = a.read_ledger(tmp_path)
    assert [r["sha256"] for r in rows] == [hashlib.sha256(v).hexdigest() for v in (b"one", b"two")]
    for row, content in zip(rows, (b"one", b"two")):
        assert (tmp_path / "files" / row["sha256"] / "file.csv").read_bytes() == content


def test_a_dropped_download_resumes_where_it_stopped(tmp_path):
    seen = []

    class Drops(httpx.SyncByteStream):
        def __iter__(self):
            yield b"first-"
            raise httpx.ReadError("dropped")

    def handler(request):
        seen.append(request.headers.get("range"))
        if len(seen) == 1:
            return httpx.Response(200, stream=Drops(), headers={"etag": '"x"', "content-length": "11"})
        assert request.headers["if-range"] == '"x"'
        return httpx.Response(206, content=b"half2", headers={"etag": '"x"', "content-length": "5", "content-range": "bytes 6-10/11"})

    assert go(handler, tmp_path)[0] == "new"
    assert seen == [None, "bytes=6-"]
    assert next(tmp_path.glob("files/*/file.csv")).read_bytes() == b"first-half2"


def test_without_a_validator_a_known_checksum_allows_resuming(tmp_path):
    seen = []

    class Drops(httpx.SyncByteStream):
        def __iter__(self):
            yield b"abc"
            raise httpx.ReadError("dropped")

    def handler(request):
        seen.append(request.headers.get("range"))
        if len(seen) == 1:
            return httpx.Response(200, stream=Drops(), headers={"content-length": "6"})
        return httpx.Response(206, content=b"def", headers={"content-length": "3", "content-range": "bytes 3-5/6"})

    assert go(handler, tmp_path, md5=hashlib.md5(b"abcdef").hexdigest())[0] == "new"
    assert seen == [None, "bytes=3-"]


def test_a_file_that_fails_the_archives_checksum_is_not_kept(tmp_path):
    with pytest.raises(ValueError, match="stated size or MD5"):
        go(lambda r: httpx.Response(200, content=b"bad"), tmp_path, md5=hashlib.md5(b"good").hexdigest())
    assert not list(tmp_path.glob("files/*/*")) and not a.read_ledger(tmp_path)


def test_a_403_is_not_retried_and_stops_the_host(tmp_path, monkeypatch):
    asked = []

    def handler(request):
        asked.append(str(request.url))
        return httpx.Response(403)

    monkeypatch.setitem(a.DATASETS, "svi", lambda c: [a.Source(URL, "a"), a.Source("https://source.test/other", "b")])
    assert a.run("svi", tmp_path, client(handler), min_free_gb=0, pause=0, sleep=lambda s: None) is False
    assert asked == [URL]
    failures = [json.loads(line) for line in (tmp_path / "svi" / "failures.jsonl").read_text().splitlines()]
    assert [f["url"] for f in failures] == [URL, "https://source.test/other"]


def test_a_429_waits_as_long_as_asked(tmp_path):
    waits, n = [], iter([429, 200])
    handler = lambda r: httpx.Response(next(n), content=b"x", headers={"retry-after": "7"})  # noqa: E731
    a.acquire(client(handler), tmp_path, a.Source(URL, "f"), {}, sleep=waits.append)
    assert waits == [7.0]


def test_names_and_listings_cannot_escape_the_folder():
    assert a._safe("../../x y.csv") == "_.._x_y.csv"
    html = '<a href="ok.csv">x</a><a href="/elsewhere.csv">x</a><a href="?C=N">x</a>'
    assert a.links(html, "https://s.test/d/") == ["https://s.test/d/ok.csv"]


def census(request, drop=""):
    """Census listings as they were on 2026-12-02, when only the December 2011 manual spelled out its year."""
    path = request.url.path
    if path.endswith("/techdocs/"):
        names = ["cpsdec2011.pdf" if y == 2011 else f"cpsdec{y % 100:02d}.pdf" for y in range(1998, 2025)]
        names = [n for n in names if n != drop]
    else:
        yy = path.split("/")[-3][2:]
        names = [f"dec{yy}pub.zip", f"dec{yy}pub.dat.gz"]
    return httpx.Response(200, text="".join(f'<a href="{n}">{n}</a>' for n in names))


def test_each_food_security_year_gets_its_own_manual_however_it_is_spelled():
    names = [s.name for s in a.food_security(client(census))]
    manuals = [n for n in names if n.startswith("cpsdec")]
    assert manuals == ["cpsdec10.pdf", "cpsdec2011.pdf", *(f"cpsdec{y}.pdf" for y in range(12, 25))]


def test_a_food_security_year_without_a_manual_is_an_error():
    with pytest.raises(ValueError, match="December 2012"):
        a.food_security(client(lambda r: census(r, drop="cpsdec12.pdf")))
