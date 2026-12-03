"""R2Store.get: a body that stalls or is cut off is read again; anything else isn't hidden."""

import io

import pytest
from botocore.exceptions import ClientError, IncompleteReadError, ReadTimeoutError, ResponseStreamingError
from botocore.response import StreamingBody

from datasites_core import store as store_module
from datasites_core.store import R2Store


class Broken:
    def __init__(self, error):
        self.error = error

    def read(self):
        raise self.error


@pytest.fixture
def r2(monkeypatch):
    monkeypatch.setattr(store_module, "READ_RETRY_WAITS", (0, 0, 0))
    store = R2Store("https://r2.invalid", "bucket", "id", "secret")
    store.calls = 0

    def serve(*answers):
        queue = list(answers)

        def get_object(**_):
            store.calls += 1
            answer = queue.pop(0)
            if isinstance(answer, ClientError):
                raise answer
            return {"Body": answer, "ETag": '"etag"'}

        monkeypatch.setattr(store.client, "get_object", get_object)

    store.serve = serve
    return store


def good():
    return StreamingBody(io.BytesIO(b"data"), 4)


@pytest.mark.parametrize(
    "error",
    [ReadTimeoutError(endpoint_url=None), ResponseStreamingError(error="cut off"), IncompleteReadError(actual_bytes=1, expected_bytes=4)],
)
def test_a_broken_body_is_read_again(r2, error):
    r2.serve(Broken(error), good())
    assert r2.get("k") == (b"data", "etag") and r2.calls == 2


def test_a_body_that_never_arrives_still_fails(r2):
    r2.serve(*[Broken(ReadTimeoutError(endpoint_url=None))] * 4)
    with pytest.raises(ReadTimeoutError):
        r2.get("k")
    assert r2.calls == 4


def test_a_missing_key_is_none_at_once_and_other_errors_are_not_retried(r2):
    r2.serve(r2.client.exceptions.NoSuchKey({"Error": {"Code": "NoSuchKey"}}, "GetObject"))
    assert r2.get("k") is None and r2.calls == 1
    r2.serve(ClientError({"Error": {"Code": "AccessDenied"}}, "GetObject"))
    with pytest.raises(ClientError):
        r2.get("k")
    assert r2.calls == 2
