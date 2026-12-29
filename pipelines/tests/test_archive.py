import hashlib
import io
import json
import zipfile

import httpx
import pytest
from boto3.exceptions import S3UploadFailedError

from datasites_core import acquire as acq
from datasites_core import archive as ar
from datasites_core.retention import collect_garbage
from datasites_core.store import PreconditionFailed, R2Store

URL = "https://source.test/"


def zipped(text: bytes) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("a.csv", text)
    return out.getvalue()


def stage(folder, name, body):
    sha = hashlib.sha256(body).hexdigest()
    path = folder / "files" / sha / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    row = {"url": URL + name, "name": name, "sha256": sha, "bytes": len(body), "etag": None, "last_modified": None}
    with (folder / "ledger.jsonl").open("a", newline="\n") as fh:
        fh.write(json.dumps(row) + "\n")
    return path, row


def serve(files, calls=None):
    def handler(request):
        name = request.url.path[1:]
        body = files[name]
        etag = f'"{hashlib.md5(body).hexdigest()}"'
        status = 304 if request.headers.get("if-none-match") == etag else 200
        if calls is not None:
            calls.append((name, status))
        return httpx.Response(status, content=b"" if status == 304 else body, headers={"etag": etag})

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_push_copies_files_and_ledger_once(tmp_path, store):
    stage(tmp_path / "d", "a.csv", b"one")
    path, row = stage(tmp_path / "d", "a.csv", b"two")
    assert ar.push(store, tmp_path, "d") == (2, 2)
    assert store.get(ar.file_key("d", row))[0] == b"two"
    assert [r["sha256"] for r in ar.load_ledger(store, "d")] == [hashlib.sha256(v).hexdigest() for v in (b"one", b"two")]
    assert ar.push(store, tmp_path, "d") == (0, 0)


def test_a_damaged_copy_is_never_archived(tmp_path, store):
    path, row = stage(tmp_path / "d", "a.csv", b"good")
    path.write_bytes(b"evil")
    with pytest.raises(ValueError, match="does not match"):
        ar.push(store, tmp_path, "d")
    assert store.list("archive/") == []


def test_verify_finds_damage_truncation_bad_zips_and_strays(tmp_path):
    folder = tmp_path / "d"
    stage(folder, "fine.zip", zipped(b"x"))
    assert ar.verify(tmp_path, "d") == []
    stage(folder, "flipped.csv", b"abc")[0].write_bytes(b"abd")
    stage(folder, "short.csv", b"abcdef")[0].write_bytes(b"abc")
    stage(folder, "gone.csv", b"gone")[0].unlink()
    stage(folder, "half.zip", zipped(b"y" * 500)[:200])  # a truncated download matches its own hash
    (folder / "files" / "stray.csv").write_bytes(b"?")
    problems = "\n".join(ar.verify(tmp_path, "d"))
    for want in ("flipped.csv: SHA-256", "short.csv: 3 bytes", "gone.csv: missing", "half.zip: not a readable ZIP", "stray.csv: not in"):
        assert want in problems
    assert "fine.zip" not in problems


def test_empty_windows_in_the_ledger_have_no_file_to_keep(tmp_path, store):
    stage(tmp_path / "d", "a.csv", b"one")
    with (tmp_path / "d" / "ledger.jsonl").open("a") as fh:
        fh.write(json.dumps({"url": URL, "sha256": None, "bytes": 0, "rows": 0}) + chr(10))
    assert ar.verify(tmp_path, "d") == []
    assert ar.push(store, tmp_path, "d") == (1, 2)


def test_verify_of_an_empty_folder_fails(tmp_path):
    assert ar.verify(tmp_path, "nothing") == ["the ledger is empty"]


def test_fetch_archives_changes_and_leaves_unchanged_files_alone(store, monkeypatch):
    files, calls = {"a.csv": b"1", "b.csv": b"1b"}, []
    monkeypatch.setitem(acq.DATASETS, "d", lambda client: [acq.Source(URL + n, n) for n in files])
    with serve(files, calls) as client:
        assert ar.fetch(store, "d", client, sleep=lambda s: None) == {"new": 2}
        files["a.csv"] = b"2"
        calls.clear()
        assert ar.fetch(store, "d", client, sleep=lambda s: None) == {"new": 1, "unchanged": 1}
    assert calls == [("a.csv", 200), ("b.csv", 304)]
    assert len(ar.load_ledger(store, "d")) == 3
    assert len(store.list("archive/d/files/")) == 3  # both versions of a.csv


def test_fetch_downloads_again_when_the_archive_lost_a_file(store, monkeypatch):
    files = {"a.csv": b"1"}
    monkeypatch.setitem(acq.DATASETS, "d", lambda client: [acq.Source(URL + n, n) for n in files])
    with serve(files) as client:
        ar.fetch(store, "d", client, sleep=lambda s: None)
        [key] = store.list("archive/d/files/")
        store._path(key).unlink()
        assert ar.fetch(store, "d", client, sleep=lambda s: None) == {"new": 1}
    assert store.exists(key)


def test_fetch_refuses_a_broken_zip_and_reports_failure(store, monkeypatch):
    files = {"a.zip": zipped(b"z" * 500)[:200]}
    monkeypatch.setitem(acq.DATASETS, "d", lambda client: [acq.Source(URL + n, n) for n in files])
    with serve(files) as client:
        assert ar.fetch(store, "d", client, sleep=lambda s: None) == {"failed": 1}
    assert store.list("archive/") == []


@pytest.mark.parametrize("error", [S3UploadFailedError("R2 said no"), OSError(28, "No space left on device")])
def test_one_failed_upload_does_not_stop_the_other_files(store, monkeypatch, error):
    files, real, left = {"a.csv": b"1", "b.csv": b"2"}, store.put_file, []
    monkeypatch.setitem(acq.DATASETS, "d", lambda client: [acq.Source(URL + n, n) for n in files])

    def put_file(key, path, *rest):
        if key.endswith("/a.csv"):
            raise error
        left.extend(path.parents[1].rglob("a.csv"))
        return real(key, path, *rest)

    store.put_file = put_file
    with serve(files) as client:
        assert ar.fetch(store, "d", client, sleep=lambda s: None) == {"failed": 1, "new": 1}
        assert left == []  # the failed file's bytes are gone before the next download
        assert [r["name"] for r in ar.load_ledger(store, "d")] == ["b.csv"]
        store.put_file = real
        assert ar.fetch(store, "d", client, sleep=lambda s: None) == {"new": 1, "unchanged": 1}


def test_a_racing_ledger_write_keeps_both_rows(store):
    mine, theirs = {"url": "m", "n": 1}, {"url": "t", "n": 2}
    real, raced = store.put, []

    def put(key, body, kind, **conditions):
        if not raced:
            raced.append(1)
            real(key, json.dumps(theirs).encode() + b"\n", kind)
        return real(key, body, kind, **conditions)

    store.put = put
    assert ar.add_rows(store, "d", [mine]) == 1
    assert ar.load_ledger(store, "d") == [theirs, mine]


def test_the_archive_cannot_be_deleted_and_gc_never_sees_it(store, tmp_path):
    from datetime import datetime, timedelta, timezone

    stage(tmp_path / "s" / "d", "a.csv", b"keep")
    ar.push(store, tmp_path / "s", "d")
    keys = store.list("archive/")
    with pytest.raises(ValueError, match="permanent"):
        store.delete(keys[0])
    with pytest.raises(ValueError, match="permanent"):
        R2Store.delete(object.__new__(R2Store), keys[0])
    store.put("raw/x/y", b"junk", "text/plain")  # control: gc does remove unreferenced raw files
    now = datetime.now(timezone.utc)
    collect_garbage(store, now=now + timedelta(days=1))
    collect_garbage(store, now=now + timedelta(days=9))
    assert store.list("archive/") == keys and not store.exists("raw/x/y")


def test_r2_uploads_stream_from_disk_with_their_hash(tmp_path):
    from types import SimpleNamespace
    import threading

    sent = {}
    r2 = object.__new__(R2Store)
    r2.bucket, r2.writes, r2._lock = "b", 0, threading.Lock()
    r2.client = SimpleNamespace(
        upload_file=lambda path, bucket, key, ExtraArgs, Config: sent.update(path=path, key=key, extra=ExtraArgs, chunk=Config.multipart_chunksize),
        head_object=lambda Bucket, Key: {"ContentLength": 3, "Metadata": {"sha256": "abc"}},
    )
    r2.put_file("archive/d/x", tmp_path / "x", "text/csv", "abc")
    assert sent["extra"]["Metadata"] == {"sha256": "abc"} and sent["chunk"] * 10_000 > 600e9  # S3 allows 10,000 parts
    assert r2.head("archive/d/x") == (3, "abc")


def test_archive_resources_are_read_from_the_store_and_checked(tmp_path, store):
    from datasites_core.publish import with_archive

    def no_network(url, etag, last_modified):
        raise AssertionError(f"fetched {url}")

    path, row = stage(tmp_path / "d", "a.csv", b"final file")
    ar.push(store, tmp_path, "d")
    get = with_archive(no_network, store)
    got = get(f"archive:d/{row['url']}", None, None)
    assert got.body == b"final file" and got.etag == row["sha256"]
    assert get(f"archive:d/{row['url']}", row["sha256"], None).not_modified
    with pytest.raises(ValueError, match="push it there first"):
        get("archive:d/https://example.org/other.csv", None, None)
    store.put(ar.file_key("d", row), b"changed", "text/csv")
    with pytest.raises(ValueError, match="SHA-256"):
        get(f"archive:d/{row['url']}", None, None)
    with pytest.raises(AssertionError, match="fetched https://example.org/x"):
        get("https://example.org/x", None, None)


def test_an_upload_r2_lost_is_an_error(tmp_path, store, monkeypatch):
    path, row = stage(tmp_path / "d", "a.csv", b"one")
    monkeypatch.setattr(store, "put_file", lambda *args: None)
    with pytest.raises(RuntimeError, match="is not in the archive after its upload"):
        ar.put_row(store, "d", row, path)


def test_a_ledger_that_never_stops_changing_is_an_error(store, monkeypatch):
    def put(*args, **conditions):
        raise PreconditionFailed("k")

    monkeypatch.setattr(store, "put", put)
    with pytest.raises(RuntimeError, match="ledger.jsonl kept changing"):
        ar.add_rows(store, "d", [{"url": "a"}])


def test_verify_finds_a_damaged_member_in_a_zip_that_matches_its_hash(tmp_path):
    body = zipped(b"hello hello")
    stage(tmp_path / "d", "bad.zip", body.replace(b"hello hello", b"hellO hello", 1))
    assert ar.verify(tmp_path, "d") == ["bad.zip: CRC error in a.csv"]


def test_fetch_stops_asking_a_host_that_refused(store, monkeypatch):
    seen = []

    def handler(request):
        seen.append(request.url.path)
        return httpx.Response(403)

    monkeypatch.setitem(
        acq.DATASETS, "d", lambda client: [acq.Source(URL + n, n) for n in ("a", "b")]
    )
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert ar.fetch(store, "d", client, sleep=lambda s: None) == {"failed": 2}
    assert seen == ["/a"]


def test_the_command_verifies_pushes_and_fetches(tmp_path, store, monkeypatch, capsys):
    monkeypatch.setattr(ar, "open_store", lambda target: store)
    path, row = stage(tmp_path / "d", "a.csv", b"one")
    assert ar.main(["verify", "--src", str(tmp_path), "d"]) == 0
    assert ar.main(["push", "--src", str(tmp_path), "d"]) == 0
    assert "d: 1 files uploaded, 1 ledger rows added" in capsys.readouterr().out
    path.write_bytes(b"two")
    assert ar.main(["verify", "--src", str(tmp_path), "d"]) == 1
    assert "d: a.csv: SHA-256 differs" in capsys.readouterr().err

    files = {"b.csv": b"1"}
    monkeypatch.setitem(
        acq.DATASETS, "svi", lambda client: [acq.Source(URL + n, n) for n in ("b.csv",)]
    )
    monkeypatch.setattr(
        ar.fetch, "__kwdefaults__", {"sleep": lambda s: None, "pause": 0}
    )
    monkeypatch.setattr(
        ar.httpx,
        "Client",
        lambda _real=httpx.Client, **kwargs: _real(
            transport=httpx.MockTransport(answer)
        ),
    )

    def answer(request):
        name = request.url.path[1:]
        return (
            httpx.Response(200, content=files[name])
            if name in files
            else httpx.Response(404)
        )

    assert ar.main(["fetch", "svi"]) == 0
    assert "svi: {'new': 1}" in capsys.readouterr().out
    files.clear()
    assert ar.main(["fetch", "svi"]) == 1


@pytest.mark.parametrize(
    "args, message",
    [(["push", "d"], "push needs --src"), (["fetch", "nope"], "no sources for nope")],
)
def test_the_command_refuses_what_it_cannot_do(args, message, capsys):
    with pytest.raises(SystemExit):
        ar.main(args)
    assert message in capsys.readouterr().err
