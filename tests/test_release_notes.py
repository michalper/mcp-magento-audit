import json
import urllib.error
from datetime import UTC, datetime, timedelta

import pytest

from mcp_magento_audit import release_notes as rn


@pytest.fixture(autouse=True)
def isolated_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(rn, "CACHE_PATH", tmp_path / "release_notes.json")


def _write_cache(entries: dict) -> None:
    rn.CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    rn.CACHE_PATH.write_text(json.dumps(entries), encoding="utf-8")


def _broken_fetch(url: str) -> str:
    raise urllib.error.URLError("boom")


def test_live_fetch_is_cached_and_returned(monkeypatch):
    payload = {
        "html_url": "https://github.com/magento/magento2/releases/tag/2.4.7",
        "published_at": "2023-03-14T00:00:00Z",
        "body": "## Highlights\n...",
    }
    monkeypatch.setattr(rn, "_fetch", lambda url: json.dumps(payload))

    result = rn.release_notes_for_version("2.4.7")

    assert result.found is True
    assert result.source == "live"
    assert result.url == payload["html_url"]
    assert result.notes == payload["body"]

    cached = json.loads(rn.CACHE_PATH.read_text(encoding="utf-8"))
    assert cached["2.4.7"]["notes"] == payload["body"]


def test_fresh_cache_is_used_without_fetching(monkeypatch):
    _write_cache(
        {
            "2.4.7": {
                "url": "https://example.test",
                "published_at": "2023-03-14T00:00:00Z",
                "notes": "cached notes",
                "fetched_at": datetime.now(UTC).isoformat(),
            }
        }
    )

    def fail_fetch(url: str) -> str:
        raise AssertionError("should not fetch when cache is fresh")

    monkeypatch.setattr(rn, "_fetch", fail_fetch)

    result = rn.release_notes_for_version("2.4.7")
    assert result.source == "cache"
    assert result.notes == "cached notes"


def test_fetch_failure_falls_back_to_stale_cache(monkeypatch):
    stale_time = datetime.now(UTC) - timedelta(days=30)
    _write_cache(
        {
            "2.4.7": {
                "url": "https://example.test",
                "published_at": "2023-03-14T00:00:00Z",
                "notes": "stale notes",
                "fetched_at": stale_time.isoformat(),
            }
        }
    )
    monkeypatch.setattr(rn, "_fetch", _broken_fetch)

    result = rn.release_notes_for_version("2.4.7")
    assert result.source == "cache"
    assert result.notes == "stale notes"


def test_fetch_failure_and_no_cache_is_unavailable(monkeypatch):
    monkeypatch.setattr(rn, "_fetch", _broken_fetch)

    result = rn.release_notes_for_version("0.0.0")

    assert result.found is False
    assert result.source == "unavailable"
    assert result.notes is None
    assert "0.0.0" in result.reason


def _capture_request(monkeypatch):
    captured: dict = {}

    class _Response:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self) -> bytes:
            return b"{}"

    def fake_urlopen(request, timeout):
        captured["headers"] = dict(request.headers)
        return _Response()

    monkeypatch.setattr(rn.urllib.request, "urlopen", fake_urlopen)
    return captured


def test_fetch_sends_no_authorization_header_without_a_token(monkeypatch):
    captured = _capture_request(monkeypatch)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)

    rn._fetch("https://api.github.com/repos/magento/magento2/releases/tags/2.4.7")

    assert "Authorization" not in captured["headers"]


def test_fetch_sends_bearer_token_from_github_token_env_var(monkeypatch):
    captured = _capture_request(monkeypatch)
    monkeypatch.setenv("GITHUB_TOKEN", "sekret")
    monkeypatch.delenv("GH_TOKEN", raising=False)

    rn._fetch("https://api.github.com/repos/magento/magento2/releases/tags/2.4.7")

    assert captured["headers"]["Authorization"] == "Bearer sekret"


def test_fetch_falls_back_to_gh_token_env_var(monkeypatch):
    captured = _capture_request(monkeypatch)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setenv("GH_TOKEN", "other-sekret")

    rn._fetch("https://api.github.com/repos/magento/magento2/releases/tags/2.4.7")

    assert captured["headers"]["Authorization"] == "Bearer other-sekret"


def _releases_page(tag_names: list[str]) -> str:
    return json.dumps([{"tag_name": name} for name in tag_names])


def test_invalid_from_version_is_not_listed():
    result = rn.release_notes_for_range("not-a-version", "2.4.7")

    assert result.listed is False
    assert "not-a-version" in result.reason


def test_invalid_to_version_is_not_listed():
    result = rn.release_notes_for_range("2.4.4", "not-a-version")

    assert result.listed is False
    assert "not-a-version" in result.reason


def test_listing_failure_is_not_listed(monkeypatch):
    monkeypatch.setattr(rn, "_fetch", _broken_fetch)

    result = rn.release_notes_for_range("2.4.4", "2.4.7")

    assert result.listed is False
    assert "releases listing" in result.reason


def test_non_list_listing_response_is_not_listed(monkeypatch):
    monkeypatch.setattr(rn, "_fetch", lambda url: json.dumps({"message": "not found"}))

    result = rn.release_notes_for_range("2.4.4", "2.4.7")

    assert result.listed is False
    assert "releases listing" in result.reason


def test_range_is_filtered_sorted_and_excludes_from_version(monkeypatch):
    monkeypatch.setattr(
        rn,
        "_fetch",
        lambda url: _releases_page(["2.4.7", "2.4.4", "2.4.6", "2.4.5", "2.4.4-p1", "not-magento"]),
    )
    monkeypatch.setattr(
        rn,
        "release_notes_for_version",
        lambda v: rn.ReleaseNotes(True, "live", f"https://example.test/{v}", None, None, None),
    )

    result = rn.release_notes_for_range("2.4.4", "2.4.6")

    assert result.listed is True
    assert result.versions == ("2.4.4-p1", "2.4.5", "2.4.6")
    assert result.truncated is False
    assert [r.url for r in result.releases] == [
        "https://example.test/2.4.4-p1",
        "https://example.test/2.4.5",
        "https://example.test/2.4.6",
    ]


def test_patch_releases_sort_numerically_not_lexicographically(monkeypatch):
    monkeypatch.setattr(
        rn, "_fetch", lambda url: _releases_page(["2.4.4-p9", "2.4.4-p10", "2.4.4-p2"])
    )
    monkeypatch.setattr(
        rn,
        "release_notes_for_version",
        lambda v: rn.ReleaseNotes(True, "live", None, None, None, None),
    )

    result = rn.release_notes_for_range("2.4.4", "2.4.5")

    assert result.versions == ("2.4.4-p2", "2.4.4-p9", "2.4.4-p10")


def test_range_beyond_cap_is_truncated(monkeypatch):
    tags = [f"2.4.{i}" for i in range(1, rn.MAX_VERSIONS_IN_RANGE + 6)]
    monkeypatch.setattr(rn, "_fetch", lambda url: _releases_page(tags))
    monkeypatch.setattr(
        rn,
        "release_notes_for_version",
        lambda v: rn.ReleaseNotes(True, "live", None, None, None, None),
    )

    result = rn.release_notes_for_range("2.4.0", "2.4.99")

    assert result.truncated is True
    assert len(result.versions) == rn.MAX_VERSIONS_IN_RANGE
