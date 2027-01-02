"""What to say when an ingest run has trouble: whose problem it is, and whether anyone has to do something.

Of the 20 alerts the datasites checks sent from 2026-10-30 to 2027-01-02, 15 came from a source, and none meant a site
was down, yet each said only "The job reported a failure". The workflows now send this report as the ping's body, and
tickharbor puts it in the alert.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from dataclasses import dataclass, field

import httpx

from .fetch import RETRY_STATUSES

# Kinds of trouble, the ones that need a person soonest first.
OURS = "ours"  # an error that didn't come from a source's answer: our code, our storage, or a file we couldn't read
CHANGED = "source-changed"  # the source moved, refuses us, or sent data that fails our checks: needs a fix from us
DOWN = "source-down"  # the source can't be reached or has a server error: usually passes by itself
ORDER = (OURS, CHANGED, DOWN)

HEADLINES = {
    OURS: "Needs a look: an error in our pipeline, or a source file it couldn't read.",
    CHANGED: "Needs a fix: a source moved, refused our request, or sent data that failed our checks.",
    DOWN: "A source is down and has missed more than one run. Usually nothing to fix on our side.",
}
STILL_SERVING = "This is about updating data. The sites keep serving the last good version."
MAX_REPORT = 1100  # tickharbor's alert shows the last 1,200 characters of the body
_SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|USERNAME")


def redact(text: str) -> str:
    """text without the value of any secret in the environment: alerts are emailed and last_error is public."""
    secrets = {v for k, v in os.environ.items() if _SECRET_NAME.search(k.upper()) and len(v) >= 6}
    for value in sorted(secrets, key=len, reverse=True):
        text = text.replace(value, "***")
    return text


def _source_errors(err: BaseException) -> Iterator[httpx.TransportError | httpx.HTTPStatusError]:
    seen: set[int] = set()
    e: BaseException | None = err
    while e is not None and id(e) not in seen:
        seen.add(id(e))
        if isinstance(e, (httpx.TransportError, httpx.HTTPStatusError)):
            yield e
        e = e.__cause__ or e.__context__


def source_error(err: BaseException) -> httpx.TransportError | httpx.HTTPStatusError | None:
    """The source's failure behind err: a connection error, a timeout or an HTTP error status, either err itself or an
    error it was raised from. None when the trouble isn't a source's answer."""
    return next(_source_errors(err), None)


def classify(err: BaseException) -> str:
    """A 4xx that followed a timeout or 5xx on the same request (fetch.request chains them) is a source under strain."""
    errors = list(_source_errors(err))
    if not errors:
        return OURS
    strained = any(isinstance(e, httpx.TransportError) or e.response.status_code in RETRY_STATUSES for e in errors)
    return DOWN if strained else CHANGED


def describe(err: BaseException) -> str:
    """One short line: 'api.worldbank.org answered 400'. Never the whole URL, which can hold a key."""
    source = source_error(err)
    if source is None:
        text = " ".join(f"{type(err).__name__}: {err}".split())
        return redact(text)[:200]
    try:
        host = source.request.url.host
    except RuntimeError:  # httpx: the request was never set
        host = "the source"
    if isinstance(source, httpx.HTTPStatusError):
        return f"{host} answered {source.response.status_code}"
    return f"{host}: {type(source).__name__}"


@dataclass
class Trouble:
    ref: str
    kind: str
    detail: str
    misses: int = 0


@dataclass
class RunReport:
    """Collects a run's outcome and writes it as plain text for the ping body."""

    checked: int = 0
    failed: list[Trouble] = field(default_factory=list)
    retrying: list[Trouble] = field(default_factory=list)  # a tolerated miss: the next run tries again

    def text(self, run_url: str | None = None) -> str:
        lines: list[str] = []
        if self.failed:
            worst = min((t.kind for t in self.failed), key=ORDER.index)
            lines += [HEADLINES[worst], STILL_SERVING, ""]
            lines += [_line(t) for t in sorted(self.failed, key=lambda t: ORDER.index(t.kind))]
        else:
            lines.append(f"OK: {self.checked} datasets checked.")
        if self.retrying:
            lines += ["", "Missed once, trying again on the next run:"]
            lines += [_line(t) for t in self.retrying]
        tail = f"\n\nRun: {run_url}" if run_url else ""
        body = redact("\n".join(lines))
        room = MAX_REPORT - len(tail)
        if len(body) > room:
            body = body[: room - 2].rstrip() + " …"
        return body + tail + "\n"


def _line(t: Trouble) -> str:
    again = f" ({t.misses} runs in a row)" if t.misses > 1 else ""
    return f"- {t.ref} [{t.kind}]: {t.detail[:220]}{again}"
