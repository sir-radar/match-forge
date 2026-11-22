from __future__ import annotations

import email.message
import email.utils
import time
import urllib.error

import pytest
from football.product import official_source_lookup as lookup


def _http(code: int, retry_after: str | None = None) -> urllib.error.HTTPError:
    headers = email.message.Message()
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    return urllib.error.HTTPError("https://query.wikidata.org/sparql", code, "x", headers, None)


def test_classify_maps_wikidata_refusals_and_retry_after_forms() -> None:
    limited = lookup.classify(_http(429, "30"))
    assert (limited.code, limited.http_status, limited.retry_after) == ("RATE_LIMITED", 429, 30.0)
    dated = lookup.classify(_http(503, email.utils.formatdate(time.time() + 120, usegmt=True)))
    assert dated.code == "UNAVAILABLE" and dated.retry_after is not None
    assert 100 <= dated.retry_after <= 121
    assert lookup.classify(_http(504)).code == "QUERY_TIMEOUT"
    assert lookup.classify(_http(403)).code == "REFUSED"
    assert lookup.classify(TimeoutError()).code == "TIMEOUT"
    assert lookup.classify(OSError("reset")).code == "NETWORK_ERROR"


class _Clock(lookup.Clock):
    def __init__(self, jitter: float = 0.0) -> None:
        super().__init__()
        self.slept: list[float] = []
        self.jitter = lambda: jitter
        self.sleep = self.slept.append


def _run(errors: list[BaseException], *, split: bool = False) -> tuple[_Clock, lookup.QueryRecord]:
    clock = _Clock()
    report = lookup.LookupReport()
    record = lookup.QueryRecord(lookup.SPARQL, 3)

    def request() -> bytes:
        if errors:
            raise errors.pop(0)
        return b"{}"

    try:
        lookup.attempt(request, record, lookup.Budget(clock, report), clock, split_on_timeout=split)
    except lookup.LookupRequestError as error:
        record.outcome = f"RAISED:{error.code}"
    return clock, record


def test_transient_failures_back_off_exponentially_and_stop_after_max_attempts() -> None:
    clock, record = _run([OSError("a"), OSError("b"), OSError("c"), OSError("d")])
    assert record.attempts == lookup.MAX_ATTEMPTS and record.outcome == "RAISED:NETWORK_ERROR"
    assert clock.slept == [1.0, 2.0]
    clock, record = _run([OSError("a")])
    assert record.outcome == "OK" and record.attempts == 2


def test_retry_after_is_honoured_only_up_to_the_cap() -> None:
    clock, record = _run([_http(429, "7")])
    assert clock.slept == [7.0] and record.outcome == "OK"
    clock, record = _run([_http(429, str(int(lookup.MAX_RETRY_AFTER_SECONDS) + 1))])
    assert clock.slept == [] and record.outcome == "RAISED:RATE_LIMITED"


def test_timeouts_are_raised_for_splitting_and_refusals_are_never_retried() -> None:
    clock, record = _run([_http(504)], split=True)
    assert record.attempts == 1 and record.outcome == "RAISED:QUERY_TIMEOUT"
    clock, record = _run([_http(403)])
    assert record.attempts == 1 and clock.slept == []


def test_backoff_is_bounded_with_jitter() -> None:
    assert lookup.backoff(1, _Clock(0.0)) == 1.0
    assert lookup.backoff(1, _Clock(1.0)) == 2.0
    assert lookup.backoff(30, _Clock(1.0)) == lookup.MAX_BACKOFF_SECONDS


def test_request_budget_stops_a_run() -> None:
    clock = _Clock()
    report = lookup.LookupReport(requests=lookup.MAX_REQUESTS)
    with pytest.raises(lookup.LookupRequestError, match="budget"):
        lookup.attempt(
            lambda: b"{}",
            lookup.QueryRecord(lookup.SPARQL, 1),
            lookup.Budget(clock, report),
            clock,
            split_on_timeout=False,
        )
    assert report.budget_exhausted
