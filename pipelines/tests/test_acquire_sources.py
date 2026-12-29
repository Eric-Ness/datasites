"""acquire.py: what each dataset's file list holds, odd answers while downloading, and the command itself."""

import hashlib
import json
from collections import namedtuple

import httpx
import pytest

from datasites_core import acquire as a

URL = "https://source.test/file.csv"
no_wait = {"sleep": lambda s: None}
Client = httpx.Client  # kept, because one test replaces httpx.Client


def client(handler):
    return Client(transport=httpx.MockTransport(handler), follow_redirects=True)


def answers(*responses):
    """A client that gives these answers in turn (an exception is raised), and the requests it saw."""
    queue, seen = list(responses), []

    def handler(request):
        seen.append(request)
        answer = queue.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    return client(handler), seen


def md5(body: bytes) -> str:
    return hashlib.md5(body).hexdigest()


def test_a_dropped_connection_is_tried_again_with_longer_waits_and_then_fails():
    c, seen = answers(
        httpx.ConnectError("no"),
        httpx.ConnectError("no"),
        httpx.Response(200, text="ok"),
    )
    waits = []
    assert a._request(c, URL, sleep=waits.append).status_code == 200
    assert waits == [5.0, 15.0]
    c, seen = answers(*[httpx.ConnectError("no")] * 5)
    with pytest.raises(httpx.ConnectError):
        a._request(c, URL, **no_wait)
    assert len(seen) == 5


def test_a_ledger_cut_off_mid_line_still_gives_the_whole_rows(tmp_path):
    assert a.read_ledger(tmp_path) == []
    (tmp_path / "ledger.jsonl").write_text('{"url": "a"}\n{"url": "b', encoding="utf-8")
    assert a.read_ledger(tmp_path) == [{"url": "a"}]


def test_a_kept_file_is_asked_about_by_date_or_trusted_by_its_md5(tmp_path):
    known = {}
    c, _ = answers(
        httpx.Response(
            200,
            content=b"x",
            headers={"last-modified": "Fri, 09 Oct 2026 19:23:07 GMT"},
        )
    )
    assert a.acquire(c, tmp_path, a.Source(URL, "f"), known, **no_wait) == "new"
    c, seen = answers(httpx.Response(304))
    assert a.acquire(c, tmp_path, a.Source(URL, "f"), known, **no_wait) == "unchanged"
    assert seen[0].headers["if-modified-since"] == "Fri, 09 Oct 2026 19:23:07 GMT"

    known[URL]["last_modified"] = (
        None  # a source with neither header, whose archive states the MD5
    )
    c, seen = answers()
    assert (
        a.acquire(c, tmp_path, a.Source(URL, "f", md5=md5(b"x")), known, **no_wait)
        == "unchanged"
    )
    assert seen == []


@pytest.mark.parametrize(
    "odd",
    [
        httpx.Response(416),
        httpx.Response(206, content=b"zzz", headers={"content-range": "bytes 0-2/6"}),
    ],
    ids=["range refused", "a different range"],
)
def test_a_resume_the_source_cannot_honour_starts_over(tmp_path, odd):
    source = a.Source(URL, "f", md5=md5(b"abcdef"))
    part = (
        tmp_path / "partial" / f"{hashlib.sha256(URL.encode()).hexdigest()[:16]}.part"
    )
    part.parent.mkdir()
    part.write_bytes(b"abc")
    c, seen = answers(odd, httpx.Response(200, content=b"abcdef"))
    assert a.acquire(c, tmp_path, source, {}, **no_wait) == "new"
    assert [r.headers.get("range") for r in seen] == ["bytes=3-", None]
    [row] = a.read_ledger(tmp_path)
    assert row["md5"] == md5(b"abcdef")


def test_a_source_that_never_finishes_is_given_up(tmp_path):
    short = [
        httpx.Response(200, content=b"ab", headers={"content-length": "9"})
        for _ in range(6)
    ]
    with pytest.raises(httpx.TransportError):
        a.acquire(answers(*short)[0], tmp_path, a.Source(URL, "f"), {}, **no_wait)
    odd = [httpx.Response(206, content=b"x") for _ in range(6)]
    with pytest.raises(RuntimeError, match="complete file"):
        a.acquire(answers(*odd)[0], tmp_path, a.Source(URL + "2", "f"), {}, **no_wait)
    assert a.read_ledger(tmp_path) == []


# --- file lists ---


def zenodo(record, files):
    return {
        f"zenodo.org/api/records/{record}": json.dumps(
            {
                "files": [
                    {"key": k, "size": 1, "checksum": f"md5:{m}"}
                    for k, m in files.items()
                ]
            }
        )
    }


def site(pages):
    """Pages by host and path; anything else is a 404."""

    def handler(request):
        body = pages.get(f"{request.url.host}{request.url.path}")
        return httpx.Response(404) if body is None else httpx.Response(200, text=body)

    return client(handler)


def test_ejscreen_uses_the_faster_mirror_only_for_identical_files():
    pages = zenodo(14767363, {"2023 a.zip": "aa", "2019.zip": "bb"})
    pages["archive.org/metadata/fed-archive-epa-combined-2026"] = json.dumps(
        {
            "files": [
                {"name": "2023_a.zip", "md5": "aa"},
                {"name": "2019.zip", "md5": "other"},
            ]
        }
    )
    found = a.ejscreen(site(pages))
    assert [s.url for s in found] == [
        "https://archive.org/download/fed-archive-epa-combined-2026/2023_a.zip",
        "https://zenodo.org/api/records/14767363",
        "https://zenodo.org/api/records/14767363/files/2019.zip/content",
    ]
    assert found[0].md5 == "aa" and found[1].name == "zenodo-14767363.json"


def test_eji_and_svi_list_the_official_files_and_the_zenodo_copy():
    eji = a.eji(site(zenodo(14675861, {"x.zip": "aa"})))
    assert (
        "https://eji.cdc.gov/Documents/Data/2024/2024_DBS/EJI_2024_United_States_GDB.zip"
        in [s.url for s in eji]
    )
    assert eji[-1] == a.Source(
        "https://zenodo.org/api/records/14675861/files/x.zip/content", "x.zip", 1, "aa"
    )
    svi = a.svi(site(zenodo(14848086, {"y.zip": "aa"})))
    names = [s.name for s in svi]
    assert len(names) == 7 * 3 + 2 + 2 + 2
    assert {
        "SVI_2000_US.csv",
        "SVI_2022_US_county.csv",
        "SVI_2022_US_ZCTA.csv",
        "PuertoRico.csv",
        "y.zip",
    } <= set(names)


def test_tri_and_echo_add_to_the_inventory_kept_in_the_repo():
    urls = [f["url"] for f in a._inventory("tri")["files"]]
    tri = a.tri(None)
    assert [s.url for s in tri[: len(urls)]] == urls
    assert [s.name for s in tri if s.name.startswith("tri_basic_")] == [
        f"tri_basic_{y}_US.csv" for y in range(1987, 2025)
    ]
    assert (
        [s.url for s in a.echo(None)]
        == [f["url"] for f in a._inventory("echo")["files"]]
        != []
    )


def test_every_release_of_the_billion_dollar_list_must_have_files():
    root = "www.ncei.noaa.gov/data/oceans/archive/arc0153/0209268/"
    pages = {
        f"{root}{n}.{n}/data/0-data/": '<a href="../">up</a><a href="sub/">d</a><a href="events%20US.csv">e</a>'
        for n in range(1, 22)
    }
    found = a.billion_dollar_disasters(site(pages))
    assert [s.name for s in found[:8]] == [
        f"events-US-1980-{y}.csv" for y in range(2017, 2025)
    ]
    assert [s.name for s in found[8:10]] == ["v1.1-metadata.xml", "v1.1-events_US.csv"]
    assert len(found) == 8 + 21 * 2
    pages[f"{root}7.7/data/0-data/"] = "nothing"
    with pytest.raises(ValueError, match="release 7.7 lists no files"):
        a.billion_dollar_disasters(site(pages))


def test_a_food_security_year_without_data_is_an_error():
    with pytest.raises(ValueError, match="2010/supp/ lists no public-use file"):
        a.food_security(client(lambda r: httpx.Response(200, text="")))


def test_embassy_air_follows_every_page_and_skips_empty_and_other_files():
    def listing(items, token=None):
        rows = "".join(
            f"<Contents><Key>airnow/EmbassyHistorical/{k}</Key><Size>{n}</Size></Contents>"
            for k, n in items
        )
        more = (
            f"<NextContinuationToken>{token}</NextContinuationToken>" if token else ""
        )
        return f'<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">{rows}{more}</ListBucketResult>'

    c, seen = answers(
        httpx.Response(
            200,
            text=listing(
                [("Hanoi/2020 a.csv", 5), ("Hanoi/", 0), ("readme.txt", 9)], "a+b/c"
            ),
        ),
        httpx.Response(200, text=listing([("Lima/2021.CSV", 5), ("empty.csv", 0)])),
    )
    found = a.embassy_air(c)
    assert [s.name for s in found] == ["Hanoi__2020_a.csv", "Lima__2021.CSV"]
    assert (
        found[0].url
        == "https://files.airnowtech.org/airnow/EmbassyHistorical/Hanoi/2020%20a.csv"
    )
    assert seen[1].url.params["continuation-token"] == "a+b/c"


def test_the_future_risk_index_comes_with_its_dictionary_and_license():
    assert [s.name for s in a.future_risk_index(None)] == [
        "NRI_Future_Risk_Master_Datasheet_12052024.xlsx", "NRI_Data_Dictionary.xlsx", "LICENSE", "NRI_Future_Risk_Technical_Document.pdf",
    ]  # fmt: skip


# --- a whole run ---


@pytest.fixture
def three(monkeypatch):
    urls = [
        "https://good.test/a.csv",
        "https://shut.test/b.csv",
        "https://shut.test/c.csv",
    ]
    monkeypatch.setitem(a.DATASETS, "svi", lambda client: a._named(urls))
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return (
            httpx.Response(403)
            if request.url.host == "shut.test"
            else httpx.Response(200, content=b"x", headers={"etag": '"1"'})
        )

    return handler, seen


def test_a_run_stops_asking_a_host_that_refused_and_logs_every_failure(
    tmp_path, three, capsys
):
    handler, seen = three
    assert (
        a.run("svi", tmp_path, client(handler), min_free_gb=0, pause=0, **no_wait)
        is False
    )
    assert seen == [
        "https://good.test/a.csv",
        "https://shut.test/b.csv",
    ]  # c.csv was never asked for
    failures = [
        json.loads(line)
        for line in (tmp_path / "svi" / "failures.jsonl").read_text().splitlines()
    ]
    assert [(f["url"][-5:], f["reason"].split(":")[0]) for f in failures] == [
        ("b.csv", "Refused"),
        ("c.csv", "Refused"),
    ]
    assert "svi: 3 files: {'new': 1, 'failed': 2}" in capsys.readouterr().out


def test_a_run_stops_before_the_disk_fills(tmp_path, three, monkeypatch):
    monkeypatch.setattr(
        a.shutil, "disk_usage", lambda path: namedtuple("Usage", "free")(10e9)
    )
    with pytest.raises(RuntimeError, match="less than 50 GB free"):
        a.run("svi", tmp_path, client(three[0]), min_free_gb=50, pause=0, **no_wait)
    assert three[1] == []


def test_the_command_reports_success_failure_and_a_list_it_cannot_read(
    tmp_path, monkeypatch, capsys
):
    pages = {"good.test/a.csv": "x"}
    monkeypatch.setattr(a.httpx, "Client", lambda **kwargs: site(pages))
    monkeypatch.setitem(
        a.DATASETS, "svi", lambda client: a._named(["https://good.test/a.csv"])
    )
    command = ["svi", "--dest", str(tmp_path), "--min-free-gb", "0", "--pause", "0"]
    assert a.main(command) == 0
    pages.clear()
    assert a.main(command) == 1

    def broken(client):
        raise ValueError("no listing")

    monkeypatch.setitem(a.DATASETS, "svi", broken)
    assert a.main(command) == 1
    assert (
        "svi: could not list its files: ValueError: no listing"
        in capsys.readouterr().err
    )
