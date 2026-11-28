"""Magento's own release notes for a given version, or every version in a
range.

Fetched from the magento/magento2 GitHub repo's Releases API — never
reconstructed from training data. Unlike `magento_versions.py`, there is no
hardcoded fallback table here: that's the whole point of this tool (the
README's own mandate is "don't answer from the model's memory"), so a
failed fetch is reported as `found=False` with a reason, never invented.

A single-version jump (e.g. 2.4.4 -> 2.4.7) skips whatever breaking changes
2.4.5/2.4.6 introduced along the way if only the final tag's notes are read
— `release_notes_for_range` fetches every version strictly after
`from_version` up to and including `to_version` instead of guessing the
sequence from a numbering scheme (patch releases like `2.4.4-p1` don't fit
a plain `X.Y.Z` pattern), by reading the real tag list from GitHub's own
releases listing. Each version's own notes still go through
`release_notes_for_version`'s existing cache, so re-running this for an
overlapping range doesn't re-fetch what's already cached and fresh.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

from . import cache

CACHE_PATH = Path.home() / ".cache" / "mcp-magento-audit" / "release_notes.json"
CACHE_TTL = timedelta(days=7)
# GitHub's own per-page cap for the releases-list endpoint; 2 pages (200
# releases) comfortably covers magento/magento2's entire release history
# (quarterly minor releases plus patch "-pN" releases since 2015) without
# open-ended pagination.
RELEASES_PER_PAGE = 100
RELEASES_LIST_PAGES = 2
MAX_VERSIONS_IN_RANGE = 15
VERSION_TAG_PATTERN = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-p(\d+))?$")


@dataclass(frozen=True)
class ReleaseNotes:
    found: bool
    source: str  # "cache" | "live" | "unavailable"
    url: str | None
    published_at: str | None
    notes: str | None
    reason: str | None


@dataclass(frozen=True)
class ReleaseNotesRange:
    from_version: str
    to_version: str
    listed: bool  # whether the GitHub releases listing itself could be fetched
    reason: str | None
    versions: tuple[str, ...]  # every version after from_version up to to_version, in order
    truncated: bool  # True if more matching versions existed than MAX_VERSIONS_IN_RANGE
    releases: tuple[ReleaseNotes, ...]  # one ReleaseNotes per entry in `versions`


def _fetch(url: str) -> str:
    headers = {"User-Agent": "mcp-magento-audit", "Accept": "application/vnd.github+json"}
    # Unauthenticated GitHub REST API calls are capped at 60/hour per IP —
    # easy to hit for a shared office/CI IP running fleet_overview/upgrade_plan
    # across many projects. An optional token raises that to 5000/hour; this
    # only ever reads public release data, so a read-only, no-scope token is
    # enough.
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=5) as response:  # nosec B310
        body: bytes = response.read()
        return body.decode("utf-8")


def _fetch_from_github(version: str) -> dict[str, Any] | None:
    safe_version = urllib.parse.quote(version, safe="")
    url = f"https://api.github.com/repos/magento/magento2/releases/tags/{safe_version}"
    try:
        data: Any = json.loads(_fetch(url))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _from_entry(entry: dict[str, Any], source: str) -> ReleaseNotes:
    return ReleaseNotes(
        found=True,
        source=source,
        url=entry.get("url"),
        published_at=entry.get("published_at"),
        notes=entry.get("notes"),
        reason=None,
    )


def release_notes_for_version(version: str) -> ReleaseNotes:
    with cache.lock_for(CACHE_PATH):
        store = cache.read(CACHE_PATH)
        entry = store.get(version)

        if entry and cache.is_fresh(entry, CACHE_TTL):
            return _from_entry(entry, "cache")

        data = _fetch_from_github(version)
        if data is not None:
            payload = {
                "url": data.get("html_url"),
                "published_at": data.get("published_at"),
                "notes": data.get("body"),
            }
            store[version] = {**payload, **cache.stamp()}
            cache.write(CACHE_PATH, store)
            return _from_entry(store[version], "live")

        if entry:
            return _from_entry(entry, "cache")

    return ReleaseNotes(
        found=False,
        source="unavailable",
        url=None,
        published_at=None,
        notes=None,
        reason=f"could not fetch release notes for Magento {version} from GitHub",
    )


def _version_sort_key(tag: str) -> tuple[int, int, int, int] | None:
    """(major, minor, patch, patch_level) for a tag like "2.4.7" (patch_level
    0) or "2.4.6-p3" (patch_level 3) — sortable and comparable, unlike the
    raw tag string ("2.4.10" < "2.4.9" lexicographically). None for any tag
    that doesn't look like a Magento release at all (e.g. a non-Magento
    collaborator's own tag, if this repo ever had one)."""
    match = VERSION_TAG_PATTERN.match(tag)
    if not match:
        return None
    major, minor, patch, patch_level = match.groups()
    return (int(major), int(minor), int(patch), int(patch_level or 0))


def _list_release_tags() -> list[str] | None:
    """Every release tag_name from the repo's own releases listing — read
    rather than guessed, since patch releases (`2.4.6-p3`) don't follow a
    predictable numbering scheme a caller could reconstruct on its own.
    None on any fetch/parse failure (caller decides how to report that)."""
    tags: list[str] = []
    for page in range(1, RELEASES_LIST_PAGES + 1):
        url = (
            "https://api.github.com/repos/magento/magento2/releases"
            f"?per_page={RELEASES_PER_PAGE}&page={page}"
        )
        try:
            data: Any = json.loads(_fetch(url))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            return None
        if not isinstance(data, list):
            return None
        page_tags = [str(entry.get("tag_name")) for entry in data if entry.get("tag_name")]
        tags.extend(page_tags)
        if len(page_tags) < RELEASES_PER_PAGE:
            break  # short page — reached the end of the listing early
    return tags


def release_notes_for_range(from_version: str, to_version: str) -> ReleaseNotesRange:
    """Every version strictly after `from_version` up to and including
    `to_version`, in ascending order, each with its own `release_notes_for_
    version` result (so it shares that function's cache rather than
    re-fetching a version this was already called for)."""

    def _empty(reason: str) -> ReleaseNotesRange:
        return ReleaseNotesRange(
            from_version=from_version,
            to_version=to_version,
            listed=False,
            reason=reason,
            versions=(),
            truncated=False,
            releases=(),
        )

    from_key = _version_sort_key(from_version)
    if from_key is None:
        return _empty(f"{from_version!r} doesn't look like a Magento version (e.g. '2.4.4')")
    to_key = _version_sort_key(to_version)
    if to_key is None:
        return _empty(f"{to_version!r} doesn't look like a Magento version (e.g. '2.4.7')")

    tags = _list_release_tags()
    if tags is None:
        return _empty("could not fetch the magento/magento2 releases listing from GitHub")

    in_range = sorted(
        {
            (key, tag)
            for tag in tags
            if (key := _version_sort_key(tag)) is not None and from_key < key <= to_key
        }
    )
    truncated = len(in_range) > MAX_VERSIONS_IN_RANGE
    versions = tuple(tag for _key, tag in in_range[:MAX_VERSIONS_IN_RANGE])

    return ReleaseNotesRange(
        from_version=from_version,
        to_version=to_version,
        listed=True,
        reason=None,
        versions=versions,
        truncated=truncated,
        releases=tuple(release_notes_for_version(version) for version in versions),
    )
