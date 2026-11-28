"""Lists Composer patches declared against installed packages.

Agencies commonly pin a fix to a vendor package via a patch file rather than
forking the package outright — the two conventions seen in practice,
`cweagans/composer-patches` and `vaimo/composer-patches`, both read patches
from composer.json's own `extra.patches` (package name -> {description:
patch path or URL}), optionally supplemented by a separate JSON file named
in `extra.patches-file` with the same `{"patches": {...}}` shape. Each
patch is a real, concrete thing that can block (or at least complicate) a
vendor package upgrade, yet none of composer.lock/`audit_security`/
`check_outdated_packages` ever look at it.

Pure JSON parsing, no subprocess — reuses `composer.py`'s own `_load_json`
(same error shape `load_project` already uses for composer.json/lock).
Only these two documented conventions are covered: an agency's own ad-hoc
patch script (e.g. a postinstall shell step copying `.patch` files by hand)
is real but has no fixed shape to detect, so this reports "no patches
declared" rather than guessing at one.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .composer import ProjectError
from .composer import _load_json as _load_json_file

MAX_STORED_PATCHES = 100


@dataclass(frozen=True)
class ComposerPatch:
    package: str
    description: str
    source: str  # the patch file path or URL, exactly as declared


@dataclass(frozen=True)
class ComposerPatchesResult:
    scanned: bool
    reason: str | None
    patch_count: int
    patches: tuple[ComposerPatch, ...]


def _empty(reason: str) -> ComposerPatchesResult:
    return ComposerPatchesResult(scanned=False, reason=reason, patch_count=0, patches=())


def _patches_file_names(extra: dict[str, Any]) -> list[str]:
    names = extra.get("patches-file")
    if isinstance(names, str):
        return [names]
    return list(names or [])


def check(project_path: Path) -> ComposerPatchesResult:
    composer_json = project_path / "composer.json"
    if not composer_json.is_file():
        return _empty(f"no composer.json in {project_path} — nothing to check")

    try:
        composer = _load_json_file(composer_json)
    except ProjectError as e:
        return _empty(str(e))

    extra = composer.get("extra") or {}
    patches_by_package: dict[str, dict[str, str]] = dict(extra.get("patches") or {})

    for patches_file_name in _patches_file_names(extra):
        try:
            patches_file = _load_json_file(project_path / patches_file_name)
        except ProjectError as e:
            return _empty(str(e))
        for package, entries in (patches_file.get("patches") or {}).items():
            patches_by_package.setdefault(package, {}).update(entries or {})

    patches = tuple(
        ComposerPatch(package=str(package), description=str(description), source=str(source))
        for package, entries in patches_by_package.items()
        for description, source in (entries or {}).items()
    )

    # `patch_count` is the true total; `patches` itself is capped so a
    # heavily-patched project can't blow up the result size.
    return ComposerPatchesResult(
        scanned=True,
        reason=None,
        patch_count=len(patches),
        patches=patches[:MAX_STORED_PATCHES],
    )
