"""Server-side editor drafts."""
import pytest

PAYLOAD = {"review_text": "寫到一半 ✍️", "scores": {"emotion": 9.5, "story": None}, "watch_dates": ["2026-12-17"]}


def test_draft_round_trip(app_db, client, admin_headers):
    assert client.get("/api/drafts", headers=admin_headers).json() == []
    assert client.get("/api/drafts/review:43", headers=admin_headers).status_code == 404

    saved = client.put("/api/drafts/review:43", json={"payload": PAYLOAD}, headers=admin_headers)
    assert saved.status_code == 200
    assert set(saved.json()) == {"key", "updated_at"} and saved.json()["key"] == "review:43"

    loaded = client.get("/api/drafts/review:43", headers=admin_headers).json()
    assert loaded == {"key": "review:43", "payload": PAYLOAD, "updated_at": saved.json()["updated_at"]}

    client.put("/api/drafts/new:1423191", json={"payload": {}}, headers=admin_headers)
    replaced = client.put("/api/drafts/review:43", json={"payload": {"review_text": "v2"}}, headers=admin_headers)
    assert replaced.json()["updated_at"] >= saved.json()["updated_at"]
    assert client.get("/api/drafts/review:43", headers=admin_headers).json()["payload"] == {"review_text": "v2"}

    listing = client.get("/api/drafts", headers=admin_headers).json()
    assert [draft["key"] for draft in listing] == ["review:43", "new:1423191"]
    assert all(set(draft) == {"key", "updated_at"} for draft in listing)

    deleted = client.delete("/api/drafts/review:43", headers=admin_headers)
    assert (deleted.status_code, deleted.content) == (204, b"")
    assert client.delete("/api/drafts/review:43", headers=admin_headers).status_code == 204
    assert [draft["key"] for draft in client.get("/api/drafts", headers=admin_headers).json()] == ["new:1423191"]


@pytest.mark.parametrize("method,path", [
    ("get", "/api/drafts"), ("get", "/api/drafts/review:1"), ("put", "/api/drafts/review:1"), ("delete", "/api/drafts/review:1"),
])
def test_drafts_require_admin(client, method, path):
    kwargs = {"json": {"payload": {}}} if method == "put" else {}
    assert getattr(client, method)(path, **kwargs).status_code == 403


def test_draft_key_and_size_limits(app_db, client, admin_headers):
    for key in ("review:0", "review:abc", "new:12:tv", "other:1", "review:", "review:1 "):
        assert client.put(f"/api/drafts/{key}", json={"payload": {}}, headers=admin_headers).status_code == 422
        assert client.get(f"/api/drafts/{key}", headers=admin_headers).status_code == 422
    assert client.put("/api/drafts/review:1", json={"payload": "text"}, headers=admin_headers).status_code == 422
    assert client.put("/api/drafts/review:1", json={}, headers=admin_headers).status_code == 422

    just_under = {"review_text": "字" * 99_000}  # three bytes each in UTF-8
    assert client.put("/api/drafts/review:1", json={"payload": just_under}, headers=admin_headers).status_code == 200
    too_big = {"review_text": "字" * 103_000}
    assert client.put("/api/drafts/review:1", json={"payload": too_big}, headers=admin_headers).status_code == 413
    assert client.get("/api/drafts/review:1", headers=admin_headers).json()["payload"] == just_under
