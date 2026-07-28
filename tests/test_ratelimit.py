from types import SimpleNamespace

import ratelimit


def setup_function():
    ratelimit.reset_rate_limits()


def test_limits_are_sliding_and_namespaced(monkeypatch):
    now = 100.0
    monkeypatch.setattr(ratelimit.time, "monotonic", lambda: now)

    assert ratelimit.check_rate_limit("visitor", scope="a", max_requests=2, window=10)
    assert ratelimit.check_rate_limit("visitor", scope="a", max_requests=2, window=10)
    assert not ratelimit.check_rate_limit("visitor", scope="a", max_requests=2, window=10)
    assert ratelimit.check_rate_limit("visitor", scope="b", max_requests=2, window=10)

    now = 111.0
    assert ratelimit.check_rate_limit("visitor", scope="a", max_requests=2, window=10)


def test_bucket_count_is_bounded(monkeypatch):
    monkeypatch.setattr(ratelimit, "_MAX_BUCKETS", 3)
    counter = iter(float(i) for i in range(20))
    monkeypatch.setattr(ratelimit.time, "monotonic", lambda: next(counter))
    for i in range(10):
        assert ratelimit.check_rate_limit(f"ip-{i}", scope="memory", window=60)
    assert len(ratelimit._hits) <= 3


def test_proxy_header_uses_rightmost_valid_ip(monkeypatch):
    monkeypatch.setattr(ratelimit, "_TRUST_PROXY_HEADERS", True)
    request = SimpleNamespace(
        client=SimpleNamespace(host="10.0.0.3"),
        headers={"x-forwarded-for": "spoofed, 198.51.100.4, 203.0.113.9"},
    )
    assert ratelimit.client_ip(request) == "203.0.113.9"
