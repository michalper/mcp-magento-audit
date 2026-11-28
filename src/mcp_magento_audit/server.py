"""MCP server — Magento project audit tools.

NOTE: in SDK `mcp` 2.x the class is called MCPServer (it was FastMCP in 1.x).
"""

from __future__ import annotations

from dataclasses import asdict
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from pydantic import Field

from .composer import ProjectError, load_project
from .composer_patches import check as check_composer_patches
from .credential_exposure import check as check_credential_exposure
from .fleet import overview as build_fleet_overview
from .module_risk import scan as scan_module_risk
from .outdated_packages import check as check_outdated
from .package_licenses import check as check_package_licenses
from .platform_requirements import check as check_platform_requirements
from .release_notes import release_notes_for_range, release_notes_for_version
from .security_audit import audit as audit_security
from .updates import check
from .upgrade_plan import build as build_upgrade_plan

try:
    _VERSION = version("mcp-magento-audit")
except PackageNotFoundError:
    _VERSION = ""

ProjectPath = Annotated[
    str, Field(description="Filesystem path to the Magento project root (holds composer.json).")
]
TargetPhp = Annotated[
    str, Field(description='Target PHP version to check compatibility against, e.g. "8.3".')
]
TargetMagento = Annotated[
    str, Field(description='Target Magento version to check compatibility against, e.g. "2.4.7".')
]


def _project_dir(path: str) -> Path:
    """Resolves `path` to an absolute directory, raising ProjectError (the
    same error type/shape `load_project` raises) if it isn't one — shared by
    the tools below that only need a directory to shell out against, not a
    parsed composer.json/composer.lock."""
    project_path = Path(path).expanduser().resolve()
    if not project_path.is_dir():
        raise ProjectError(f"{project_path} is not a directory")
    return project_path


server = MCPServer(
    name="mcp-magento-audit",
    version=_VERSION,
    instructions=(
        "Magento project audit: compatibility with a target PHP/Magento version, "
        "quality of custom modules, dependency security. "
        "Tools read the files of the project pointed to by the user — "
        "never guess the project's state, always call the tool."
    ),
)


@server.tool(
    name="get_project_status",
    description=(
        "Reads composer.json and composer.lock of the given Magento project and "
        "returns its state: Magento version, PHP requirement, package count and "
        "the list of packages abandoned by their authors. Call this first for a fast, "
        "composer-only overview before the deeper (and slower) checks like "
        "check_updates, scan_module_risk or build_upgrade_plan."
    )
)
def project_status(path: ProjectPath) -> dict[str, Any]:
    """Returns the basic state of the project at `path`."""
    try:
        project = load_project(path)
    except ProjectError as e:
        return {"error": str(e)}

    return {
        "path": str(project.path),
        "magento_version": project.magento_version,
        "php_requirement": project.project_php_requirement,
        "package_count": len(project.packages),
        "abandoned": [p.name for p in project.abandoned_packages],
    }


@server.tool(
    description=(
        "Checks the given Magento project against a target PHP and Magento version, "
        "with two independent signals: a per-package verdict ('ok', 'blocks' or "
        "'unknown') from declared composer.lock PHP requirements, and code_compatibility "
        "— whether the project's own code would actually need changes under the target "
        "PHP, via a Rector dry-run (declared requirements are often just '*', which alone "
        "gives a false sense of readiness). The PHP requirement for the target Magento "
        "version comes from a local cache, a live fetch, or an offline fallback table, in "
        "that order — the result says which one was used."
    )
)
def check_updates(
    path: ProjectPath, target_php: TargetPhp, target_magento: TargetMagento
) -> dict[str, Any]:
    """Checks `path` against `target_php` and `target_magento`."""
    try:
        project = load_project(path)
    except ProjectError as e:
        return {"error": str(e)}

    result = check(project, target_php=target_php, target_magento=target_magento)

    return asdict(result)


@server.tool(
    name="scan_module_risk",
    description=(
        "Scans the given Magento project's custom code for coding-standard violations, "
        "static-analysis issues and dead-code/quality suggestions by shelling out to the "
        "project's own vendor/bin/phpcs, vendor/bin/phpstan and vendor/bin/rector. phpcs: "
        "if the project has its own phpcs.xml(.dist), that configuration is used as-is; "
        "otherwise falls back to the Magento2 standard on app/code. phpstan and rector: "
        "only run if the project has its own phpstan.neon(.dist)/rector.php — unlike phpcs "
        "there is no safe generic fallback (no paths/level/extensions/rule sets to guess), "
        "so they're skipped rather than guessing. rector's findings are reported as "
        "severity=warning (suggestions, not pass/fail violations). A fourth, separate check "
        "(vendor_phpcs) scans third-party vendor/ Magento modules (type magento2-module in "
        "composer.lock, excluding magento/* core) with the bare Magento2 standard — the "
        "scanned package list is in vendor_packages, and those issues carry scope='vendor' "
        "(vs 'app_code' for the rest) so callers can tell code they can fix from code they "
        "can't. A fifth check (object_manager_misuse) is a plain regex scan over app/code's "
        "own .php/.phtml files for ObjectManager::getInstance() — not a phpcs sniff: "
        "magento-coding-standard's only built-in check for this fires solely inside .phtml "
        "templates, not in Model/Block/Helper classes where bypassing constructor DI is "
        "arguably more harmful. A sixth check (core_overrides) flags app/code classes that "
        "redeclare a class already present in vendor/magento/* under the exact same fully "
        "qualified name (a copy-pasted core file, not a legitimate di.xml preference/plugin) "
        "— severity=error, so unlike the previous two it does become a build_upgrade_plan "
        "blocker, since that silently blocks safely updating the vendor copy it shadows. A "
        "seventh check (dangling_references) flags app/code's own di.xml (preference/plugin), "
        "events.xml (observer), crontab.xml (job), layout XML (block/uiComponent), "
        "indexer.xml and schema.graphqls (@resolver) naming a PHP class that doesn't "
        "resolve to any known class or virtualType — a stale reference left behind by a "
        "rename or removal, invisible to phpcs/phpstan/rector since none of them analyze "
        "XML. severity=warning, not a build_upgrade_plan blocker. An eighth check "
        "(legacy_schema) flags app/code modules still using the procedural "
        "Setup/InstallSchema.php/Setup/UpgradeSchema.php classes instead of a declarative "
        "etc/db_schema.xml (deprecated since Magento 2.3) — severity=warning, informational "
        "only. Each tool reports scanned=false with a reason when it can't run, instead of "
        "staying silent."
    )
)
def module_risk(path: ProjectPath) -> dict[str, Any]:
    """Scans the custom code of the project at `path` for rule violations."""
    try:
        project_path = _project_dir(path)
    except ProjectError as e:
        return {"error": str(e)}

    return asdict(scan_module_risk(project_path))


@server.tool(
    name="audit_security",
    description=(
        "Checks every installed package in the given Magento project's composer.lock — "
        "core Magento, third-party vendor/ extensions, dev dependencies, not just custom "
        "app/code — against known security advisories via `composer audit`. Returns "
        "scanned=false with a reason (e.g. no composer.lock, composer not found) rather "
        "than silently reporting zero advisories when the check never ran."
    )
)
def security_audit(path: ProjectPath) -> dict[str, Any]:
    """Checks the installed packages of the project at `path` for known advisories."""
    try:
        project_path = _project_dir(path)
    except ProjectError as e:
        return {"error": str(e)}

    return asdict(audit_security(project_path))


@server.tool(
    name="check_outdated_packages",
    description=(
        "Checks every installed package in the given Magento project's composer.lock "
        "against `composer outdated` to report which ones have a newer version available "
        "— independent of audit_security (known CVEs) and check_updates (compatibility with "
        "a target PHP/Magento version): a package can be behind on releases with neither of "
        "those issues, and that's still tech debt worth surfacing. Each package's own "
        "latest-status (e.g. semver-safe-update vs update-possible) is included as reported "
        "by Composer. Returns scanned=false with a reason (e.g. no composer.lock, composer "
        "not found) rather than silently reporting zero outdated packages."
    )
)
def outdated_packages(path: ProjectPath) -> dict[str, Any]:
    """Checks the installed packages of the project at `path` for available updates."""
    try:
        project_path = _project_dir(path)
    except ProjectError as e:
        return {"error": str(e)}

    return asdict(check_outdated(project_path))


@server.tool(
    name="check_platform_requirements",
    description=(
        "Checks whether the PHP binary/extensions actually visible to `composer` right now "
        "satisfy every installed package's platform requirement, via `composer "
        "check-platform-reqs --format=json` — a different signal from check_updates, which "
        "only compares *declared* composer.lock version ranges against a *target* PHP "
        "version and never looks at extensions at all. Only requirements that fail "
        "(status missing or failed) are reported; a passing requirement isn't actionable "
        "and would just be noise. Note: this reports on whatever environment this MCP "
        "server's own `composer` call runs in, which may differ from the project's real "
        "production PHP-FPM environment — see MCP_MAGENTO_AUDIT_EXEC_PREFIX in the README "
        "if that's only reachable inside a dev container. Returns scanned=false with a "
        "reason (e.g. no composer.lock, composer not found) rather than silently reporting "
        "zero failed requirements."
    )
)
def platform_requirements(path: ProjectPath) -> dict[str, Any]:
    """Checks the project at `path`'s installed packages against the PHP/extensions
    actually available right now."""
    try:
        project_path = _project_dir(path)
    except ProjectError as e:
        return {"error": str(e)}

    return asdict(check_platform_requirements(project_path))


@server.tool(
    name="list_package_licenses",
    description=(
        "Lists the declared license of every installed package in the given Magento "
        "project's composer.lock, via `composer licenses --format=json`. Purely "
        "informational, raw decision-support data — whether a given license (or mix of "
        "licenses across a project) is acceptable is a legal/business call for a human to "
        "make, not something this tool judges. Returns scanned=false with a reason (e.g. "
        "no composer.lock, composer not found) rather than silently reporting zero packages."
    )
)
def package_licenses(path: ProjectPath) -> dict[str, Any]:
    """Lists the declared license of every installed package of the project at `path`."""
    try:
        project_path = _project_dir(path)
    except ProjectError as e:
        return {"error": str(e)}

    return asdict(check_package_licenses(project_path))


@server.tool(
    name="audit_composer_patches",
    description=(
        "Lists Composer patches declared against installed packages in the given Magento "
        "project's composer.json, reading the extra.patches (package -> {description: "
        "patch path/URL}) convention used by both the cweagans/composer-patches and "
        "vaimo/composer-patches plugins, plus any extra.patches-file it points to. Each "
        "patch is a real, concrete thing that can block or complicate a vendor package "
        "upgrade, yet composer.lock/audit_security/check_outdated_packages never surface "
        "it. Pure JSON parsing, no subprocess. Only these two documented conventions are "
        "covered — an agency's own ad-hoc patch script has no fixed shape to detect, so "
        "this reports zero patches rather than guessing at one. Returns scanned=false with "
        "a reason (e.g. no composer.json, a declared patches-file that couldn't be read) "
        "rather than silently reporting zero patches."
    )
)
def composer_patches(path: ProjectPath) -> dict[str, Any]:
    """Lists Composer patches declared in the project at `path`'s composer.json."""
    try:
        project_path = _project_dir(path)
    except ProjectError as e:
        return {"error": str(e)}

    return asdict(check_composer_patches(project_path))


@server.tool(
    name="check_vcs_credential_exposure",
    description=(
        "Checks the given Magento project's git repository for two concrete, high-"
        "confidence signs of a committed credential, scoped to files `git ls-files` says "
        "are already tracked (what's actually been committed, not what .gitignore "
        "currently excludes): (1) app/etc/env.php tracked by git at all — it holds the "
        "database password and crypt key; (2) an AWS access key ID or a PEM private key "
        "header appearing in any other git-tracked file under app/code. Deliberately not a "
        "generic entropy/secret scanner — only these two patterns, chosen for being "
        "essentially never a false positive, the same near-zero false-positive bar every "
        "other check here holds itself to. Returns scanned=false with a reason (e.g. not a "
        "git repository, git not installed) rather than silently reporting zero findings."
    )
)
def vcs_credential_exposure(path: ProjectPath) -> dict[str, Any]:
    """Checks the project at `path`'s git repository for committed credentials."""
    try:
        project_path = _project_dir(path)
    except ProjectError as e:
        return {"error": str(e)}

    return asdict(check_credential_exposure(project_path))


@server.tool(
    description=(
        "Fetches Magento's own release notes for a given version from the "
        "magento/magento2 GitHub repo's Releases API — never reconstructs them from "
        "training data. Returns found=false with a reason when nothing could be "
        "fetched, rather than guessing what a release might have contained."
    )
)
def fetch_release_notes(
    version: Annotated[
        str, Field(description='Magento version to fetch release notes for, e.g. "2.4.7".')
    ],
) -> dict[str, Any]:
    """Fetches release notes for Magento `version` (e.g. '2.4.7')."""
    return asdict(release_notes_for_version(version))


@server.tool(
    name="fetch_release_notes_range",
    description=(
        "Fetches Magento's own release notes for every version strictly after "
        "from_version up to and including to_version — not just the final tag. A "
        "multi-version jump (e.g. 2.4.4 -> 2.4.7) can skip breaking changes introduced in "
        "the versions in between if only the final tag's notes are read; this reads the "
        "real list of intermediate versions (including patch releases like 2.4.4-p1) from "
        "GitHub's own releases listing instead of guessing a numbering scheme. Each "
        "version's own notes go through fetch_release_notes's own cache, capped at 15 "
        "versions per call (truncated=true if more existed) to bound GitHub API usage — "
        "set GITHUB_TOKEN/GH_TOKEN (see README) if this is run often from a shared IP. "
        "Returns listed=false with a reason when the releases listing itself couldn't be "
        "fetched, rather than guessing what versions might exist."
    )
)
def fetch_release_notes_range(
    from_version: Annotated[
        str,
        Field(description='Magento version to fetch release notes after, e.g. "2.4.4".'),
    ],
    to_version: Annotated[
        str,
        Field(description='Magento version to fetch release notes up to, e.g. "2.4.7".'),
    ],
) -> dict[str, Any]:
    """Fetches release notes for every Magento version after `from_version` up to and
    including `to_version`."""
    return asdict(release_notes_for_range(from_version, to_version))


@server.tool(
    name="build_upgrade_plan",
    description=(
        "Builds an upgrade plan for the given Magento project against a target PHP and "
        "Magento version by combining check_updates, scan_module_risk, audit_security, "
        "check_outdated_packages and fetch_release_notes. The verdict is a list of concrete "
        "blockers (composer constraints, code that Rector flags as needing changes, "
        "phpcs/phpstan errors in the project's own app/code, security advisories against "
        "installed packages), each with its own reason — not a single abstract score. "
        "check_outdated_packages and vendor/-scope scan_module_risk issues are informational "
        "only (included in the full result, not in blockers): being behind on releases, or a "
        "third-party module's own code quality, don't block *this* upgrade the way an "
        "app/code error or a composer constraint does. ready=true only when the blockers "
        "list is empty, but check 'unverified' too: it lists any signal that couldn't run "
        "at all (e.g. phpstan/rector not installed, or composer missing for "
        "audit_security/check_outdated_packages), which ready=true does not account for."
    )
)
def upgrade_plan(
    path: ProjectPath, target_php: TargetPhp, target_magento: TargetMagento
) -> dict[str, Any]:
    """Builds an upgrade plan for `path` against `target_php` and `target_magento`."""
    try:
        project = load_project(path)
    except ProjectError as e:
        return {"error": str(e)}

    return asdict(build_upgrade_plan(project, target_php=target_php, target_magento=target_magento))


@server.tool(
    name="build_fleet_overview",
    description=(
        "Triages many Magento projects at once against a target PHP/Magento version — "
        "'which of these N stores can be upgraded today'. Runs only check_updates per "
        "project (composer-constraint verdicts, plus code_compatibility if the project has "
        "its own rector.php) — deliberately not the full build_upgrade_plan, since "
        "scan_module_risk's phpcs/phpstan/rector and audit_security's/"
        "check_outdated_packages' composer calls are each seconds-to-minutes and don't scale "
        "across a whole fleet in one call. A project reported blocked=false here can still "
        "have scan_module_risk/audit_security findings that build_upgrade_plan would catch "
        "— call build_upgrade_plan per project afterward for the full picture. A project "
        "that fails to load (bad path, missing composer files) is reported with its own "
        "error instead of failing the whole batch."
    )
)
def fleet_overview(
    paths: Annotated[
        list[str],
        Field(
            description="Filesystem paths to the Magento project roots to triage, one per project."
        ),
    ],
    target_php: TargetPhp,
    target_magento: TargetMagento,
) -> dict[str, Any]:
    """Triages the projects at `paths` against `target_php` and `target_magento`."""
    return asdict(build_fleet_overview(paths, target_php=target_php, target_magento=target_magento))


def main() -> None:
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
