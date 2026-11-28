"""Lists the declared license of every installed package.

Shells out to `composer licenses --format=json` instead of reimplementing
license detection — it already reads every installed package's own
`composer.json` `license` field. Deliberately raw, decision-support data,
not a verdict: whether a given license (or mix of licenses across a
project) is acceptable is a legal/business call for a human to make, not
something this tool judges — the same stance the README takes on upgrade
readiness generally ("this is a decision-support tool, not an oracle").

Shares `_process.find_composer` with `security_audit`/`outdated_packages`/
`platform_requirements`.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ._process import extract_json as _extract_json
from ._process import run as _run_process
from ._process import run_composer_json as _run_composer_json

TIMEOUT_SECONDS = 120
MAX_STORED_PACKAGES = 200


@dataclass(frozen=True)
class PackageLicense:
    package: str
    version: str
    licenses: tuple[str, ...]


@dataclass(frozen=True)
class PackageLicensesResult:
    scanned: bool
    reason: str | None
    package_count: int
    packages: tuple[PackageLicense, ...]


def _run(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return _run_process(args, cwd, TIMEOUT_SECONDS)


def _parse_report(stdout: str) -> tuple[PackageLicense, ...]:
    report: Any = _extract_json(stdout)
    return tuple(
        PackageLicense(
            package=str(name),
            version=str(entry.get("version", "")),
            licenses=tuple(str(license_name) for license_name in entry.get("license") or []),
        )
        for name, entry in (report.get("dependencies") or {}).items()
    )


def _empty(reason: str) -> PackageLicensesResult:
    return PackageLicensesResult(scanned=False, reason=reason, package_count=0, packages=())


def check(project_path: Path) -> PackageLicensesResult:
    if not (project_path / "composer.lock").is_file():
        return _empty("no composer.lock in project — nothing to check")

    packages, reason = _run_composer_json(
        project_path,
        subcommand="licenses",
        extra_args=["--format=json"],
        runner=_run,
        parse=_parse_report,
    )
    if reason is not None or packages is None:
        return _empty(reason or "composer licenses did not return a valid report")

    # `package_count` is the true total; `packages` itself is capped so a
    # project with hundreds of dependencies can't blow up the result size.
    return PackageLicensesResult(
        scanned=True,
        reason=None,
        package_count=len(packages),
        packages=packages[:MAX_STORED_PACKAGES],
    )
