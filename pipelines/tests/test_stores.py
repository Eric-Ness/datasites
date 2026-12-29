"""LocalStore and R2Store behave alike: conditions, listings, missing keys, and which errors are passed on."""

from datetime import datetime, timedelta, timezone

import pytest
from botocore.exceptions import ClientError
from botocore.stub import Stubber

from datasites_core import store as s


@pytest.fixture
def r2():
    """An R2Store whose S3 client accepts only the requests a test expects."""
    store = s.R2Store("https://r2.invalid", "bucket", "id", "secret")
    with Stubber(store.client) as stub:
        store.stub = stub
        yield store
        stub.assert_no_pending_responses()


def test_r2_writes_carry_their_condition_and_return_the_bare_etag(r2):
    sent = {"Bucket": "bucket", "Key": "k", "Body": b"x", "ContentType": "text/plain"}
    r2.stub.add_response("put_object", {"ETag": '"e1"'}, sent)
    r2.stub.add_response("put_object", {"ETag": '"e2"'}, {**sent, "IfMatch": '"e1"'})
    r2.stub.add_response("put_object", {"ETag": '"e3"'}, {**sent, "IfNoneMatch": "*"})
    assert r2.put("k", b"x", "text/plain") == "e1"
    assert r2.put("k", b"x", "text/plain", if_match="e1") == "e2"
    assert r2.put("k", b"x", "text/plain", if_none_match=True) == "e3"
    assert r2.writes == 3


def test_a_lost_race_is_told_apart_from_other_r2_errors(r2):
    r2.stub.add_client_error("put_object", "PreconditionFailed", http_status_code=412)
    with pytest.raises(s.PreconditionFailed):
        r2.put("k", b"x", "text/plain", if_match="old")
    r2.stub.add_client_error("put_object", "AccessDenied", http_status_code=403)
    with pytest.raises(ClientError):
        r2.put("k", b"x", "text/plain")
    assert r2.writes == 0


def test_r2_missing_keys_are_none_or_false_and_other_errors_are_raised(r2):
    r2.stub.add_response(
        "head_object", {"ContentLength": 5, "Metadata": {"sha256": "ab"}}
    )
    r2.stub.add_response("head_object", {"ContentLength": 5})
    assert r2.head("k") == (5, "ab") and r2.exists("k") is True
    r2.stub.add_client_error("head_object", "404", http_status_code=404)
    r2.stub.add_client_error("head_object", "404", http_status_code=404)
    assert r2.head("k") is None and r2.exists("k") is False
    for ask in (r2.head, r2.exists):
        r2.stub.add_client_error("head_object", "403", http_status_code=403)
        with pytest.raises(ClientError):
            ask("k")


def test_r2_listings_follow_every_page(r2):
    written = datetime(2026, 10, 1, 9, tzinfo=timezone(timedelta(hours=-4)))
    pages = [
        {
            "IsTruncated": True,
            "NextContinuationToken": "t",
            "Contents": [{"Key": "a/1", "LastModified": written}],
        },
        {"IsTruncated": False, "Contents": [{"Key": "a/2", "LastModified": written}]},
    ]
    asked = [
        {"Bucket": "bucket", "Prefix": "a/"},
        {"Bucket": "bucket", "Prefix": "a/", "ContinuationToken": "t"},
    ]
    for _ in range(2):
        for page, params in zip(pages, asked):
            r2.stub.add_response("list_objects_v2", page, params)
    assert r2.list("a/") == ["a/1", "a/2"]
    utc = datetime(2026, 10, 1, 13, tzinfo=timezone.utc)
    assert r2.list_dated("a/") == [("a/1", utc), ("a/2", utc)]
    r2.stub.add_response(
        "list_objects_v2", {"IsTruncated": False}, {"Bucket": "bucket", "Prefix": "z/"}
    )
    assert r2.list("z/") == []


def test_r2_deletes_anything_but_the_archive(r2):
    r2.stub.add_response("delete_object", {}, {"Bucket": "bucket", "Key": "blobs/x"})
    r2.delete("blobs/x")
    with pytest.raises(ValueError, match="permanent"):
        r2.delete("archive/x")


def test_the_local_store_keeps_keys_inside_its_folder_and_honours_conditions(store):
    for key in ("/etc/x", "a/../../x"):
        with pytest.raises(ValueError, match="bad key"):
            store.get(key)
    assert store.list("") == [] and store.head("k") is None
    etag = store.put("k", b"1", "text/plain", if_none_match=True)
    with pytest.raises(s.PreconditionFailed, match="already exists"):
        store.put("k", b"2", "text/plain", if_none_match=True)
    with pytest.raises(s.PreconditionFailed, match="changed since"):
        store.put("k", b"2", "text/plain", if_match="stale")
    store.put("k", b"2", "text/plain", if_match=etag)
    assert store.get("k")[0] == b"2" and store.writes == 2


def test_open_store_names_the_variables_that_are_missing(monkeypatch, tmp_path):
    names = ("R2_ENDPOINT", "R2_BUCKET", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY")
    for name in names:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DATASITES_ROOT", str(tmp_path))
    local = s.open_store("local")
    assert isinstance(local, s.LocalStore) and local.root == tmp_path / ".data" / "r2"
    with pytest.raises(ValueError, match="unknown target 'prod'"):
        s.open_store("prod")
    monkeypatch.setenv("R2_BUCKET", "b")
    with pytest.raises(
        RuntimeError, match="R2_ENDPOINT, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY$"
    ):
        s.open_store("staging")
    for name in names:
        monkeypatch.setenv(name, "https://r2.invalid" if name == "R2_ENDPOINT" else "b")
    store = s.open_store("production")
    assert isinstance(store, s.R2Store) and store.bucket == "b"
