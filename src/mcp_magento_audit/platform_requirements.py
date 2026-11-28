"""Checks whether the environment actually satisfies every installed
package's platform requirement (PHP version, PHP extensions) — not just the
declared version ranges `check_updates` compares against a *target* version.

Shells out to `composer check-platform-reqs --format=json` instead of
reimplementing extension/version detection: it already walks every installed
package's own `require` (`php`, `ext-*`, `lib-*`) and checks it against the
PHP binary/extensions actually visible to `composer` right now. A project
can declare `require.php: "*"` and still be missing `ext-intl` or `ext-soap`
— invisible to `check_updates`, which only ever compares version ranges, not
extensions.

Like `audit_security`/`check_outdated_packages`, only requirements that
don't pass (`missing`/`failed`) are reported — composer's own `success`
entries for every PHP version/extension that's fine aren't actionable and
would just be noise.

Same caveat as every other subprocess-based check here: this reports on the
environment `composer` itself runs in, which may not be the project's real
production PHP-FPM environment (e.g. a CLI build missing an extension FPM
has, or vice versa) — see the README's `MCP_MAGENTO_AUDIT_EXEC_PREFIX`
section if that environment is only reachable inside a dev container.

Shares `_process.find_composer` with `security_audit`/`outdated_packages`.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ._process import run as _run_process
from ._process import run_composer_json as _run_composer_json

TIMEOUT_SECONDS = 120
MAX_STORED_REQUIREMENTS = 50


@dataclass(frozen=True)
class PlatformRequirement:
    name: str  # "php" or "ext-<name>"/"lib-<name>"
    status: str  # "missing" (not present at all) | "failed" (present, wrong version)
    installed_version: str  # composer's own "n/a" when status is "missing"
    required_by: str | None  # the package that declares this requirement, or "__root__"
    constraint: str | None


@dataclass(frozen=True)
class PlatformRequirementsResult:
    scanned: bool
    reason: str | None
    failed_count: int
    failed: tuple[PlatformRequirement, ...]


def _run(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return _run_process(args, cwd, TIMEOUT_SECONDS)


def _parse_report(stdout: str) -> tuple[PlatformRequirement, ...]:
    # Unlike phpcs/phpstan/the other composer subcommands here, this one's
    # own JSON report is a top-level array, not an object — `_extract_json`
    # assumes an object (it searches for the first "{"), so this parses the
    # array directly instead. composer's own human-readable preamble
    # ("Checking platform requirements...") goes to stderr, confirmed
    # against a real `composer check-platform-reqs` run, so stdout itself
    # is already clean JSON with nothing to skip past.
    start = stdout.find("[")
    if start == -1:
        raise json.JSONDecodeError("no JSON array found in output", stdout, 0)
    report: Any = json.loads(stdout[start:])
    failed = []
    for entry in report:
        status = str(entry.get("status", ""))
        if status not in ("missing", "failed"):
            continue
        failed_requirement = entry.get("failed_requirement") or {}
        failed.append(
            PlatformRequirement(
                name=str(entry.get("name", "")),
                status=status,
                installed_version=str(entry.get("version", "")),
                required_by=failed_requirement.get("source"),
                constraint=failed_requirement.get("constraint"),
            )
        )
    return tuple(failed)


def _empty(reason: str) -> PlatformRequirementsResult:
    return PlatformRequirementsResult(scanned=False, reason=reason, failed_count=0, failed=())


def check(project_path: Path) -> PlatformRequirementsResult:
    if not (project_path / "composer.lock").is_file():
        return _empty("no composer.lock in project — nothing to check")

    failed, reason = _run_composer_json(
        project_path,
        subcommand="check-platform-reqs",
        extra_args=["--format=json"],
        runner=_run,
        parse=_parse_report,
    )
    if reason is not None or failed is None:
        return _empty(reason or "composer check-platform-reqs did not return a valid report")

    # `failed_count` is the true total; `failed` itself is capped so a
    # badly-mismatched environment can't blow up the result size while
    # still letting the caller see how much worse it actually is.
    return PlatformRequirementsResult(
        scanned=True,
        reason=None,
        failed_count=len(failed),
        failed=failed[:MAX_STORED_REQUIREMENTS],
    )
