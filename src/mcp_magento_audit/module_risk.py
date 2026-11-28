"""Scan a project's custom code for Magento rule violations.

Shells out to the audited project's own tools instead of reimplementing
deprecated-API detection or type analysis:

- `vendor/bin/phpcs` with the `Magento2` coding standard (from
  `magento/magento-coding-standard`) — legacy API usage, PHP-compatibility
  and security sniffs.
- `vendor/bin/phpstan` (typically with `bitexpert/phpstan-magento`) — type
  errors and misuse of Magento's DI/plugin/interceptor magic that phpcs's
  pattern-based sniffs can't see.
- `vendor/bin/rector` with the project's *own* `rector.php` (dead code,
  code-quality rules — not the PHP-version compatibility check, which lives
  in `php_compatibility.py` with its own, synthetic, throwaway config: a
  target PHP version isn't something a project's own rector.php would be
  tuned for).

All three are only run against the project's *own* configuration
(`phpcs.xml`/`phpcs.xml.dist`, `phpstan.neon`/`.dist`, `rector.php`) when
present, instead of forcing ours — agencies commonly tune these (excluded
sniffs, baselines, a narrower scan scope, skipped rules). phpcs has an
official bare `--standard=Magento2` fallback for projects without their own
config; phpstan and rector have no equivalent (no `paths`/level/extensions,
or rule sets, to guess), so they are skipped entirely without one, rather
than guessing.

A fourth, separate check (`vendor_phpcs`) covers the one thing the three
above deliberately don't: third-party Magento modules installed in
`vendor/` (marketplace extensions, agency-bought modules) rather than
`app/code`. It's phpcs-only, always with the bare `Magento2` standard (never
the project's own `phpcs.xml` — that's tuned for the project's own code, not
a vendor's) — no phpstan or rector, deliberately: static-analysis findings
on someone else's code aren't actionable the same way `app/code`'s are, and
without the project's own bootstrap config, broad phpstan runs over
arbitrary third-party packages are noisy and prone to false positives. The
target packages are discovered from `composer.lock`: every package of type
`magento2-module` that isn't `magento/*` (core, not a third-party module, and
already covered by `security_audit`'s CVE check for known vulnerabilities
rather than coding-standard violations).

A fifth check (`object_manager_misuse`) is a plain-Python regex scan over
`app/code`'s own `.php`/`.phtml` files for `ObjectManager::getInstance()` —
not a phpcs sniff. Confirmed directly against `magento/magento-coding-standard`'s
own source (`Magento2/Sniffs/Templates/ObjectManagerSniff.php`): the standard's
*only* built-in check for this is `Magento2.Templates.ObjectManagerUsageFound`,
and it only fires inside `.phtml` templates — direct ObjectManager usage in a
Model/Block/Helper class (arguably the more harmful case, since it bypasses
constructor DI in business logic, not just a template) isn't covered by phpcs
at all. No subprocess involved, so there's no "tool not found" failure mode —
`scanned=false` only if `app/code` itself couldn't be read.

A sixth check (`core_overrides`) flags `app/code` classes that redeclare a
class already present in `vendor/magento/*` under the exact same fully
qualified name — a copy-pasted core file, not a legitimate `di.xml`
`preference`/plugin (those reference the original class, they don't
duplicate it). It's `severity="error"`, so — unlike the two checks above,
both `warning` — it *does* become an `upgrade_plan` blocker: a literal
core-class duplicate silently blocks safely updating the vendor copy it
shadows. Indexes every class in `vendor/magento/*` once by bare class name
(an O(1) dict lookup per app/code candidate, not a filesystem walk per
candidate) before comparing FQCNs. `scanned=false` only if there's no
`vendor/magento` at all — can't rule out an override without a reference
copy of core to compare against.

A seventh check (`dangling_references`) flags `app/code`'s own declarative XML
config (`di.xml` `preference`/`plugin`, `events.xml` `observer`, `crontab.xml`
`job`, layout XML `block`/`uiComponent`, `indexer.xml`, `schema.graphqls`
`@resolver`) naming a PHP class that doesn't actually exist anywhere in the
project — the classic "renamed/removed the class, forgot the XML still
pointed at it" bug, invisible to phpcs/phpstan/rector since none of them
analyze XML. Verified empirically against a real Magento core checkout
(~5100 references checked, true noise rate ≈0% — the only hits were two
likely-genuine-but-harmless typos in core's own di.xml). `severity="warning"`
(not an `upgrade_plan` blocker) given that even core itself has a harmless
bare non-namespaced placeholder reference — not confident enough yet in the
zero-false-positive rate on arbitrary agency code to block an upgrade on it.
Also pure Python, no subprocess.

An eighth check (`legacy_schema`) flags `app/code` modules still using the
procedural `Setup/InstallSchema.php`/`Setup/UpgradeSchema.php` classes to
define their database schema — deprecated since Magento 2.3 in favor of a
declarative `etc/db_schema.xml`, and a common source of friction on later
upgrades (no automatic schema diffing/rollback, no `bin/magento setup:db:
declaration:generate-whitelist` support). `severity="warning"`, not an
`upgrade_plan` blocker: the file working today doesn't mean it's broken,
just that it's on a deprecated path. Plain filename matching under each
module's own `Setup/` directory, no subprocess — doesn't attempt to
distinguish "still needed for something declarative schema genuinely can't
express" from "never migrated", the same reason `<sequence>`-completeness
was declined above: that distinction needs reading what the class actually
does, not just that it exists.

`issue_count` on the result is always the true total found by each tool;
the `issues` list itself is capped per tool (`MAX_STORED_ISSUES_PER_TOOL`) so
one badly-neglected module can't blow up the result size while still
letting the caller see how much worse it actually is than what's shown.
"""

from __future__ import annotations

import functools
import json
import re
import subprocess
import xml.etree.ElementTree as ET  # nosec B405 - ET's default (expat) parser never resolves external entities, so no XXE; entity-expansion DoS isn't addressed here, same as this project's other XML/JSON parsing
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple

from ._process import extract_json as _extract_json
from ._process import run as _run_process
from .composer import Project, ProjectError
from .composer import load_project as _load_project

STANDARD = "Magento2"
FALLBACK_TARGET = "app/code"
TIMEOUT_SECONDS = 120
VENDOR_SCAN_TIMEOUT_SECONDS = 300
MAX_STORED_ISSUES_PER_TOOL = 50
# phpstan's own default (128M) reliably crashes on a real Magento-scale
# project reflecting the full framework (confirmed against a real module) -
# the project's own dev docs already recommend 2G for exactly this reason.
PHPSTAN_MEMORY_LIMIT = "2G"
PHPCS_CONFIG_FILE_NAMES = ("phpcs.xml", "phpcs.xml.dist")
PHPSTAN_CONFIG_FILE_NAMES = ("phpstan.neon", "phpstan.neon.dist", "phpstan.dist.neon")
RECTOR_CONFIG_FILE_NAMES = ("rector.php",)
OBJECT_MANAGER_PATTERN = re.compile(r"\bObjectManager\s*::\s*getInstance\s*\(")
OBJECT_MANAGER_FILE_EXTENSIONS = (".php", ".phtml")
LEGACY_SCHEMA_FILE_NAMES = ("InstallSchema.php", "UpgradeSchema.php")
CLASS_DECLARATION_PATTERN = re.compile(r"\b(?:class|interface|trait|enum)\s+(\w+)")
NAMESPACE_DECLARATION_PATTERN = re.compile(r"^\s*namespace\s+([\w\\]+)\s*;", re.MULTILINE)
# "extends"/"implements" immediately after "class" is PHP anonymous-class
# syntax (`new class extends Foo`), not a named declaration — both are
# reserved words, so neither can ever be a real class/interface/trait name.
NOT_A_CLASS_NAME = frozenset({"extends", "implements"})


def _blank_comments_and_strings(text: str) -> str:
    """Blanks every `//`/`#`/`/* */` comment and `'...'`/`"..."` string
    literal, keeping just the newlines each one contained (dropping
    everything else) — so code like `// see class Foo` or a `"...class
    Foo..."` string literal doesn't get mistaken for a real declaration,
    while a later match's `text.count("\\n", 0, pos)` still lands on the
    same line number as in the original file.

    A single linear pass over `text`, not a regex: an earlier `(?:\\.|[^"\\])*`-
    style regex here was a real ReDoS — confirmed directly, a ~40KB `.php`
    file consisting mostly of alternating double-quote/backslash characters with no actual
    closing quote took several seconds to blank, because the regex engine
    retries the same failed string-match attempt from scratch at every
    quote character. Since `scan_module_risk` runs this over every file
    under a project's `vendor/` — including third-party extensions never
    written by this project's own author — that file content is
    effectively untrusted input, not just test fixtures. This scan is
    O(len(text)) regardless of content, with one accepted behavior change
    for the pathological case: a comment/string that never closes before
    EOF blanks to EOF (fails safe) instead of the old regex's "that
    alternative never matches, so none of it is blanked" — verified against
    the old regex to produce byte-identical output on 50,000 *well-formed*
    (every comment/string properly closed, as any syntactically valid PHP
    file is) randomly generated samples; they only diverge on malformed
    input that could never be real PHP source to begin with."""
    out: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""

        if ch == "/" and nxt == "/":
            end = text.find("\n", i)
            i = n if end == -1 else end
            continue

        if ch == "#":
            end = text.find("\n", i)
            i = n if end == -1 else end
            continue

        if ch == "/" and nxt == "*":
            end = text.find("*/", i + 2)
            end = n if end == -1 else end + 2
            out.append("\n" * text.count("\n", i, end))
            i = end
            continue

        if ch == "'" or ch == '"':
            quote = ch
            j = i + 1
            while j < n:
                if text[j] == "\\" and j + 1 < n:
                    j += 2
                    continue
                if text[j] == quote:
                    j += 1
                    break
                j += 1
            out.append("\n" * text.count("\n", i, j))
            i = j
            continue

        out.append(ch)
        i += 1
    return "".join(out)


# (tag, attributes-that-name-a-PHP-class) pairs this checks — the handful of
# Magento XML dialects empirically verified against real core (di.xml
# preference/plugin, events.xml observer, crontab.xml job, layout XML
# block/uiComponent, indexer.xml indexer/saveHandler). Deliberately not a
# blanket "any attribute called type/class anywhere" — that would also catch
# unrelated attributes like xsi:type (a schema type, not a class) or a
# layout block's own `name=` identifier.
XML_REFERENCE_ATTRS: dict[str, tuple[str, ...]] = {
    "preference": ("for", "type"),
    "plugin": ("type",),
    "observer": ("instance",),
    "job": ("instance",),
    "block": ("class",),
    "uiComponent": ("class",),
    "indexer": ("class",),
    "saveHandler": ("class",),
}
# Generated at compile-time by Magento's DI compiler, never present on disk —
# a reference ending in one of these resolves if the class it decorates does.
GENERATED_CLASS_SUFFIXES = ("\\Proxy", "\\Interceptor")
# schema.graphqls is GraphQL SDL, not XML: `@resolver(class: "Vendor\\Module\\Class")`
# — each backslash is escaped as `\\` inside the string literal.
GRAPHQL_RESOLVER_PATTERN = re.compile(r'@resolver\(\s*class:\s*"([^"]+)"')


@dataclass(frozen=True)
class Issue:
    # "phpcs" | "phpstan" | "rector" | "object_manager" | "core_override" | "dangling_reference"
    tool: str
    file: str
    line: int
    severity: str  # "error" | "warning"
    source: str
    message: str
    scope: str = "app_code"  # "app_code" | "vendor"


@dataclass(frozen=True)
class ToolRun:
    scanned: bool
    reason: str | None
    target: str


@dataclass(frozen=True)
class ModuleRiskResult:
    phpcs: ToolRun
    phpstan: ToolRun
    rector: ToolRun
    vendor_phpcs: ToolRun
    vendor_packages: tuple[str, ...]
    object_manager_misuse: ToolRun
    core_overrides: ToolRun
    dangling_references: ToolRun
    legacy_schema: ToolRun
    issue_count: int
    issues: tuple[Issue, ...]


def _run(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return _run_process(args, cwd, TIMEOUT_SECONDS)


def _run_vendor(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return _run_process(args, cwd, VENDOR_SCAN_TIMEOUT_SECONDS)


def _relative(file_path: str, project_path: Path) -> str:
    try:
        return str(Path(file_path).relative_to(project_path))
    except ValueError:
        return file_path


def _find_config(project_path: Path, names: tuple[str, ...]) -> Path | None:
    for name in names:
        candidate = project_path / name
        if candidate.is_file():
            return candidate
    return None


def _parse_phpcs_report(
    stdout: str, project_path: Path, *, scope: str = "app_code"
) -> tuple[Issue, ...]:
    report: Any = _extract_json(stdout)
    issues: list[Issue] = []
    for file_path, file_report in (report.get("files") or {}).items():
        relative = _relative(file_path, project_path)
        issues.extend(
            Issue(
                tool="phpcs",
                file=relative,
                line=int(message.get("line") or 0),
                severity=str(message.get("type", "")).lower(),
                source=str(message.get("source", "")),
                message=str(message.get("message", "")),
                scope=scope,
            )
            for message in file_report.get("messages") or []
        )
    return tuple(issues)


def _parse_phpstan_report(stdout: str, project_path: Path) -> tuple[Issue, ...]:
    report: Any = _extract_json(stdout)
    issues: list[Issue] = []
    for file_path, file_report in (report.get("files") or {}).items():
        relative = _relative(file_path, project_path)
        issues.extend(
            Issue(
                tool="phpstan",
                file=relative,
                line=int(message.get("line") or 0),
                severity="error",
                source=str(message.get("identifier", "")),
                message=str(message.get("message", "")),
            )
            for message in file_report.get("messages") or []
        )
    # Generic errors not attached to a specific file (e.g. config problems,
    # autoload failures) — not tied to one module's code, but still a real
    # finding that would otherwise silently vanish.
    for generic_error in report.get("errors") or []:
        message = (
            str(generic_error.get("message", generic_error))
            if isinstance(generic_error, dict)
            else str(generic_error)
        )
        issues.append(
            Issue(tool="phpstan", file="", line=0, severity="error", source="", message=message)
        )
    return tuple(issues)


def _parse_rector_report(stdout: str, project_path: Path) -> tuple[Issue, ...]:
    report: Any = _extract_json(stdout)
    issues: list[Issue] = []
    for file_diff in report.get("file_diffs") or []:
        # rector reports paths already relative to `cwd` (= project_path) —
        # unlike phpcs/phpstan, which report absolute paths.
        relative = str(file_diff.get("file", ""))
        for change in file_diff.get("changes") or []:
            rule = str(change.get("rector", ""))
            issues.append(
                Issue(
                    tool="rector",
                    file=relative,
                    line=int(change.get("line") or 0),
                    severity="warning",  # a dry-run suggestion, not a pass/fail violation
                    source=rule,
                    message=f"{rule} would change this",
                )
            )
    return tuple(issues)


def _execute(
    *,
    binary_path: Path,
    binary_label: str,
    install_hint: str,
    args: list[str],
    project_path: Path,
    target: str,
    parse: Callable[[str, Path], tuple[Issue, ...]],
    runner: Callable[[list[str], Path], subprocess.CompletedProcess[str]],
) -> tuple[ToolRun, tuple[Issue, ...]]:
    if not binary_path.is_file():
        location = binary_path.relative_to(project_path)
        reason = f"{binary_label} not found at {location} — install it with `{install_hint}`"
        return ToolRun(scanned=False, reason=reason, target=target), ()

    try:
        result = runner(args, project_path)
    except (OSError, subprocess.TimeoutExpired) as e:
        reason = f"could not run {binary_label}: {e}"
        return ToolRun(scanned=False, reason=reason, target=target), ()

    try:
        issues = parse(result.stdout, project_path)
    except (json.JSONDecodeError, AttributeError):
        detail = result.stderr.strip() or result.stdout.strip()
        reason = f"{binary_label} did not return a valid report: {detail}"
        return ToolRun(scanned=False, reason=reason, target=target), ()

    return ToolRun(scanned=True, reason=None, target=target), issues


def _run_filesystem_scan(
    *,
    target: str,
    failure_label: str,
    scan: Callable[[], tuple[Issue, ...]],
) -> tuple[ToolRun, tuple[Issue, ...]]:
    """Shared by the pure-Python checks (`object_manager_misuse`,
    `core_overrides`): runs `scan`, converting an `OSError` into the same
    `scanned=False` shape `_execute` gives the subprocess-based checks, so
    neither caller hand-rolls the try/except itself."""
    try:
        issues = scan()
    except OSError as e:
        return ToolRun(scanned=False, reason=f"{failure_label}: {e}", target=""), ()
    return ToolRun(scanned=True, reason=None, target=target), issues


def _run_phpcs(project_path: Path) -> tuple[ToolRun, tuple[Issue, ...]]:
    config = _find_config(project_path, PHPCS_CONFIG_FILE_NAMES)

    if config is not None:
        extra_args: list[str] = []
        target = config.name
    else:
        target_dir = project_path / "app" / "code"
        if not target_dir.is_dir():
            return ToolRun(scanned=True, reason=None, target=FALLBACK_TARGET), ()
        extra_args = [f"--standard={STANDARD}", str(target_dir)]
        target = FALLBACK_TARGET

    phpcs_path = project_path / "vendor" / "bin" / "phpcs"
    return _execute(
        binary_path=phpcs_path,
        binary_label="phpcs",
        install_hint="composer require --dev magento/magento-coding-standard",
        args=[str(phpcs_path), "--report=json", *extra_args],
        project_path=project_path,
        target=target,
        parse=_parse_phpcs_report,
        runner=_run,
    )


def _run_phpstan(project_path: Path) -> tuple[ToolRun, tuple[Issue, ...]]:
    config = _find_config(project_path, PHPSTAN_CONFIG_FILE_NAMES)
    if config is None:
        reason = "no phpstan.neon(.dist) in project — skipping static analysis"
        return ToolRun(scanned=False, reason=reason, target=""), ()

    phpstan_path = project_path / "vendor" / "bin" / "phpstan"
    return _execute(
        binary_path=phpstan_path,
        binary_label="phpstan",
        install_hint="composer require --dev phpstan/phpstan",
        args=[
            str(phpstan_path),
            "analyse",
            "--no-progress",
            "--error-format=json",
            f"--memory-limit={PHPSTAN_MEMORY_LIMIT}",
        ],
        project_path=project_path,
        target=config.name,
        parse=_parse_phpstan_report,
        runner=_run,
    )


def _run_rector(project_path: Path) -> tuple[ToolRun, tuple[Issue, ...]]:
    config = _find_config(project_path, RECTOR_CONFIG_FILE_NAMES)
    if config is None:
        reason = "no rector.php in project — skipping dead-code/quality checks"
        return ToolRun(scanned=False, reason=reason, target=""), ()

    rector_path = project_path / "vendor" / "bin" / "rector"
    return _execute(
        binary_path=rector_path,
        binary_label="rector",
        install_hint="composer require --dev rector/rector",
        # No --config override: unlike php_compatibility.py's synthetic,
        # throwaway config, this deliberately uses whatever rule sets the
        # project's own rector.php picked (dead code, code quality, ...).
        args=[
            str(rector_path),
            "process",
            "--dry-run",
            "--no-progress-bar",
            "--output-format=json",
        ],
        project_path=project_path,
        target=config.name,
        parse=_parse_rector_report,
        runner=_run,
    )


def _discover_vendor_modules(
    project_path: Path, project: Project | None = None
) -> list[Path] | None:
    """Third-party (non-`magento/*`) `magento2-module` packages actually
    present under `vendor/`. Returns None when composer.lock/composer.json
    couldn't be read at all (can't determine the target list — different
    from a project that has them but legitimately has no such packages).

    `project`, when the caller already loaded one (e.g. `upgrade_plan.build`,
    which needs it for `check_updates` too), is reused as-is instead of
    re-reading and re-parsing composer.json/composer.lock from disk."""
    if project is None:
        try:
            project = _load_project(project_path)
        except ProjectError:
            return None

    vendor_root = (project_path / "vendor").resolve()
    targets = []
    for package in project.packages:
        if package.type != "magento2-module" or package.name.startswith("magento/"):
            continue
        package_dir = (project_path / "vendor" / package.name).resolve()
        if vendor_root in package_dir.parents and package_dir.is_dir():
            targets.append(package_dir)
    return targets


def _run_vendor_phpcs(
    project_path: Path, project: Project | None = None
) -> tuple[ToolRun, tuple[Path, ...], tuple[Issue, ...]]:
    targets = _discover_vendor_modules(project_path, project)
    if targets is None:
        reason = (
            "no composer.json/composer.lock — can't determine third-party vendor/ Magento modules"
        )
        return ToolRun(scanned=False, reason=reason, target=""), (), ()
    if not targets:
        return ToolRun(scanned=True, reason=None, target="vendor"), (), ()

    phpcs_path = project_path / "vendor" / "bin" / "phpcs"
    target_desc = f"vendor ({len(targets)} third-party magento2-module package(s))"
    run, issues = _execute(
        binary_path=phpcs_path,
        binary_label="phpcs",
        install_hint="composer require --dev magento/magento-coding-standard",
        # Bare --standard=Magento2, never the project's own phpcs.xml — that
        # ruleset is tuned for the project's own code, not a vendor's.
        args=[str(phpcs_path), "--report=json", f"--standard={STANDARD}", *map(str, targets)],
        project_path=project_path,
        target=target_desc,
        parse=functools.partial(_parse_phpcs_report, scope="vendor"),
        runner=_run_vendor,
    )
    return run, tuple(targets), issues


def _scan_object_manager_misuse(project_path: Path) -> tuple[ToolRun, tuple[Issue, ...]]:
    target_dir = project_path / "app" / "code"
    if not target_dir.is_dir():
        return ToolRun(scanned=True, reason=None, target=FALLBACK_TARGET), ()

    def _scan() -> tuple[Issue, ...]:
        issues: list[Issue] = []
        files = [
            f
            for ext in OBJECT_MANAGER_FILE_EXTENSIONS
            for f in target_dir.rglob(f"*{ext}")
            if f.is_file()
        ]
        for file_path in files:
            raw_text = file_path.read_text(encoding="utf-8", errors="replace")
            text = _blank_comments_and_strings(raw_text)
            for match in OBJECT_MANAGER_PATTERN.finditer(text):
                line = text.count("\n", 0, match.start()) + 1
                issues.append(
                    Issue(
                        tool="object_manager",
                        file=_relative(str(file_path), project_path),
                        line=line,
                        severity="warning",
                        source="ObjectManagerUsageFound",
                        message=(
                            "Direct ObjectManager::getInstance() call bypasses dependency "
                            "injection — inject the needed class via the constructor instead."
                        ),
                        scope="app_code",
                    )
                )
        return tuple(issues)

    return _run_filesystem_scan(
        target=FALLBACK_TARGET,
        failure_label=f"could not scan {FALLBACK_TARGET}",
        scan=_scan,
    )


def _scan_legacy_schema(project_path: Path) -> tuple[ToolRun, tuple[Issue, ...]]:
    target_dir = project_path / "app" / "code"
    if not target_dir.is_dir():
        return ToolRun(scanned=True, reason=None, target=FALLBACK_TARGET), ()

    def _scan() -> tuple[Issue, ...]:
        issues: list[Issue] = []
        for file_name in LEGACY_SCHEMA_FILE_NAMES:
            for file_path in target_dir.rglob(f"Setup/{file_name}"):
                if not file_path.is_file():
                    continue
                issues.append(
                    Issue(
                        tool="legacy_schema",
                        file=_relative(str(file_path), project_path),
                        line=1,
                        severity="warning",
                        source=file_name,
                        message=(
                            f"{file_name} uses the procedural schema-installation API, "
                            "deprecated since Magento 2.3 in favor of a declarative "
                            "etc/db_schema.xml — migrate to avoid friction on later upgrades."
                        ),
                        scope="app_code",
                    )
                )
        return tuple(issues)

    return _run_filesystem_scan(
        target=FALLBACK_TARGET,
        failure_label="could not scan for legacy schema installers",
        scan=_scan,
    )


def _declared_classes(file_path: Path) -> list[tuple[str, str, int]]:
    """Returns (fqcn, class_name, line) triples declared in a PHP file — one
    namespace per file is assumed (Magento's own PSR-4 convention), applied
    to every class/interface/trait/enum keyword found in it. Comments and
    string literals are blanked out first so text like `// see class Foo` or
    a `"...class Foo..."` string doesn't get mistaken for a real
    declaration."""
    raw_text = file_path.read_text(encoding="utf-8", errors="replace")
    text = _blank_comments_and_strings(raw_text)
    namespace_match = NAMESPACE_DECLARATION_PATTERN.search(text)
    namespace = namespace_match.group(1) if namespace_match else ""
    declared = []
    for match in CLASS_DECLARATION_PATTERN.finditer(text):
        name = match.group(1)
        if name in NOT_A_CLASS_NAME:
            continue
        fqcn = f"{namespace}\\{name}" if namespace else name
        line = text.count("\n", 0, match.start()) + 1
        declared.append((fqcn, name, line))
    return declared


class PhpClassScan(NamedTuple):
    by_name: dict[str, list[tuple[str, Path, int]]]
    fqcns: set[str]


def _scan_php_classes(root: Path, index_under: Path | None = None) -> PhpClassScan:
    """One pass over every `.php` file under `root`: both the by-bare-name
    index (`core_overrides` needs "is there a class with this short name" —
    an O(1) dict lookup instead of a filesystem walk per candidate) and the
    flat FQCN set (`dangling_references` needs "does this exact FQCN
    exist") come from the same `_declared_classes` call per file, so a
    shared `vendor/` or `app/code` tree is only read and regexed once for
    both checks instead of once each (they used to each walk it on their
    own).

    `index_under`, when given, skips adding a class to the index unless it's
    under that subtree of `root` — `core_overrides` only cares about
    vendor/magento, so there's no point building index entries (vs. just the
    flat FQCN set, which `dangling_references` needs from all of `root`) for
    the rest of a large vendor/ tree that it would discard anyway. A
    nonexistent `root` yields no files at all (`rglob` on a missing
    directory simply produces nothing), same as the caller not asking for a
    scan in the first place."""
    index: dict[str, list[tuple[str, Path, int]]] = {}
    fqcns: set[str] = set()
    for php_file in root.rglob("*.php"):
        if not php_file.is_file():
            continue
        for fqcn, name, line in _declared_classes(php_file):
            fqcns.add(fqcn)
            if index_under is None or index_under in php_file.parents:
                index.setdefault(name, []).append((fqcn, php_file, line))
    return PhpClassScan(index, fqcns)


def _scan_core_overrides(
    project_path: Path,
    app_classes_future: Future[PhpClassScan],
    vendor_classes_future: Future[PhpClassScan],
) -> tuple[ToolRun, tuple[Issue, ...]]:
    app_code_dir = project_path / "app" / "code"
    vendor_magento_dir = project_path / "vendor" / "magento"

    if not app_code_dir.is_dir():
        return ToolRun(scanned=True, reason=None, target=FALLBACK_TARGET), ()
    if not vendor_magento_dir.is_dir():
        reason = "no vendor/magento — can't tell whether app/code redeclares a core class"
        return ToolRun(scanned=False, reason=reason, target=""), ()

    def _scan() -> tuple[Issue, ...]:
        # An OSError raised while walking the shared tree propagates from
        # `.result()` here same as it would from a plain filesystem walk
        # inlined into this function, so `_run_filesystem_scan` below still
        # catches it and reports this check's own scanned=False.
        app_index = app_classes_future.result().by_name
        vendor_index = vendor_classes_future.result().by_name

        issues: list[Issue] = []
        for name, app_entries in app_index.items():
            for fqcn, app_file, line in app_entries:
                # vendor_index was built with index_under=vendor_magento_dir,
                # so every entry here is already under vendor/magento.
                for vendor_fqcn, vendor_file, _vendor_line in vendor_index.get(name, ()):
                    if vendor_fqcn != fqcn:
                        continue
                    issues.append(
                        Issue(
                            tool="core_override",
                            file=_relative(str(app_file), project_path),
                            line=line,
                            severity="error",
                            source=fqcn,
                            message=(
                                f"{fqcn} redeclares a class that already exists in "
                                f"{_relative(str(vendor_file), project_path)} — silently "
                                "blocks safe updates to that core file; use a plugin or "
                                "di.xml preference instead of copy-pasting it."
                            ),
                            scope="app_code",
                        )
                    )
        return tuple(issues)

    return _run_filesystem_scan(
        target="app/code vs vendor/magento",
        failure_label="could not scan for core overrides",
        scan=_scan,
    )


def _scan_xml_file(xml_file: Path) -> tuple[list[str], set[str]]:
    """Attribute values naming a PHP class, from the handful of (tag,
    attribute) pairs in `XML_REFERENCE_ATTRS` — covers di.xml, events.xml,
    crontab.xml, layout XML and indexer.xml in one pass, since each tag name
    only ever appears in one of those dialects — plus any `virtualType`
    declarations in the same file (a virtualType is a DI-container alias,
    not a real class, but just as valid a `preference`/`plugin`/`observer`/
    `job` target as one). di.xml has both; parsing it once here in a single
    pass instead of via two separate functions/walks avoids `ET.parse`-ing
    it twice."""
    try:
        tree = ET.parse(xml_file)  # nosec B314 - expat doesn't resolve external entities
    except ET.ParseError:
        return [], set()
    references: list[str] = []
    virtual_types: set[str] = set()
    for element in tree.getroot().iter():
        references.extend(
            value
            for attr in XML_REFERENCE_ATTRS.get(element.tag, ())
            if (value := element.get(attr))
        )
        if element.tag == "virtualType" and (name := element.get("name")):
            virtual_types.add(name.lstrip("\\"))
    return references, virtual_types


def _graphql_class_references(schema_file: Path) -> list[str]:
    """`@resolver(class: "...")` targets from a `schema.graphqls` file —
    GraphQL SDL, not XML, so this is a plain regex instead of `ET.parse`.
    Each backslash in the FQCN is escaped as `\\\\` inside the string
    literal; collapsed back to a single backslash here."""
    text = schema_file.read_text(encoding="utf-8", errors="replace")
    return [m.group(1).replace("\\\\", "\\") for m in GRAPHQL_RESOLVER_PATTERN.finditer(text)]


def _resolves(candidate: str, known: set[str], virtual_types: set[str]) -> bool:
    if candidate in known or candidate in virtual_types:
        return True
    for suffix in GENERATED_CLASS_SUFFIXES:
        if candidate.endswith(suffix) and candidate[: -len(suffix)] in known | virtual_types:
            return True
    return False


def _scan_dangling_references(
    project_path: Path,
    app_classes_future: Future[PhpClassScan],
    vendor_classes_future: Future[PhpClassScan],
) -> tuple[ToolRun, tuple[Issue, ...]]:
    app_code_dir = project_path / "app" / "code"
    vendor_dir = project_path / "vendor"

    if not app_code_dir.is_dir():
        return ToolRun(scanned=True, reason=None, target=FALLBACK_TARGET), ()

    def _issue(candidate: str, file_path: Path) -> Issue:
        return Issue(
            tool="dangling_reference",
            file=_relative(str(file_path), project_path),
            line=1,
            severity="warning",
            source=candidate,
            message=(
                f"{candidate} is referenced here but doesn't resolve to any known class — "
                "likely a stale reference left behind by a rename or removal."
            ),
            scope="app_code",
        )

    def _scan() -> tuple[Issue, ...]:
        # An OSError raised while walking the shared tree propagates from
        # `.result()` here same as it would from a plain filesystem walk
        # inlined into this function, so `_run_filesystem_scan` below still
        # catches it and reports this check's own scanned=False.
        known = app_classes_future.result().fqcns
        virtual_types: set[str] = set()
        if vendor_dir.is_dir():
            known = known | vendor_classes_future.result().fqcns
            for di_file in vendor_dir.rglob("di.xml"):
                if not di_file.is_file():
                    continue
                _refs, file_virtual_types = _scan_xml_file(di_file)
                virtual_types |= file_virtual_types

        issues: list[Issue] = []
        xml_refs: list[tuple[Path, list[str]]] = []
        for xml_file in app_code_dir.rglob("*.xml"):
            if not xml_file.is_file():
                continue
            references, file_virtual_types = _scan_xml_file(xml_file)
            virtual_types |= file_virtual_types
            xml_refs.append((xml_file, references))

        for xml_file, references in xml_refs:
            for value in references:
                candidate = value.lstrip("\\")
                # A real Magento FQCN always sits under a vendor namespace —
                # a bare, unqualified token (seen even in core's own di.xml,
                # as an inert placeholder) could never resolve either way.
                if "\\" not in candidate or _resolves(candidate, known, virtual_types):
                    continue
                issues.append(_issue(candidate, xml_file))
        for schema_file in app_code_dir.rglob("schema.graphqls"):
            if not schema_file.is_file():
                continue
            for value in _graphql_class_references(schema_file):
                candidate = value.lstrip("\\")
                if "\\" not in candidate or _resolves(candidate, known, virtual_types):
                    continue
                issues.append(_issue(candidate, schema_file))
        return tuple(issues)

    return _run_filesystem_scan(
        target=FALLBACK_TARGET,
        failure_label="could not scan for dangling class references",
        scan=_scan,
    )


def _cap(issues: tuple[Issue, ...]) -> tuple[Issue, ...]:
    """Caps the stored issues, keeping errors over warnings when truncating
    (insertion order alone could bury a real error behind earlier warnings)."""
    prioritized = sorted(issues, key=lambda i: i.severity != "error")
    return tuple(prioritized[:MAX_STORED_ISSUES_PER_TOOL])


def scan(project_path: Path, project: Project | None = None) -> ModuleRiskResult:
    """`project`, when the caller (`upgrade_plan.build`) already loaded one,
    is reused by `vendor_phpcs` instead of re-reading composer.json/
    composer.lock from disk."""
    app_code_dir = project_path / "app" / "code"
    vendor_dir = project_path / "vendor"
    vendor_magento_dir = vendor_dir / "magento"

    # All 8 checks are independent of one another (each only reads from
    # project_path), so they run concurrently rather than strictly in
    # sequence — the 3 subprocess-based checks release the GIL while
    # waiting on phpcs/phpstan/rector, and the pure-Python regex/XML scans
    # don't contend with them, matching the fan-out already used by
    # upgrade_plan.build()/fleet.overview(). core_overrides/dangling_references
    # block (inside their own worker thread) on app_classes_future/
    # vendor_classes_future, both submitted to this *same* pool — max_workers
    # must stay comfortably above the number of tasks submitted below (10
    # today) or a future addition here could deadlock a saturated pool.
    with ThreadPoolExecutor(max_workers=16) as executor:
        phpcs_future = executor.submit(_run_phpcs, project_path)
        phpstan_future = executor.submit(_run_phpstan, project_path)
        rector_future = executor.submit(_run_rector, project_path)
        vendor_phpcs_future = executor.submit(_run_vendor_phpcs, project_path, project)
        object_manager_future = executor.submit(_scan_object_manager_misuse, project_path)
        legacy_schema_future = executor.submit(_scan_legacy_schema, project_path)

        # core_overrides and dangling_references both need every PHP class
        # declared under app/code and vendor/ — computed once here and
        # handed to both as futures (resolved lazily inside each one's own
        # _scan(), so an OSError still surfaces as that check's own
        # scanned=False via _run_filesystem_scan) instead of each
        # re-walking and re-regexing the same .php files independently.
        # `rglob` on a nonexistent directory just yields nothing, so these
        # don't need an app_code_dir.is_dir()/vendor_dir.is_dir() guard here.
        app_classes_future = executor.submit(_scan_php_classes, app_code_dir)
        vendor_classes_future = executor.submit(_scan_php_classes, vendor_dir, vendor_magento_dir)

        core_overrides_future = executor.submit(
            _scan_core_overrides, project_path, app_classes_future, vendor_classes_future
        )
        dangling_references_future = executor.submit(
            _scan_dangling_references, project_path, app_classes_future, vendor_classes_future
        )

        phpcs_run, phpcs_issues = phpcs_future.result()
        phpstan_run, phpstan_issues = phpstan_future.result()
        rector_run, rector_issues = rector_future.result()
        vendor_phpcs_run, vendor_packages, vendor_phpcs_issues = vendor_phpcs_future.result()
        object_manager_run, object_manager_issues = object_manager_future.result()
        core_overrides_run, core_overrides_issues = core_overrides_future.result()
        dangling_references_run, dangling_references_issues = dangling_references_future.result()
        legacy_schema_run, legacy_schema_issues = legacy_schema_future.result()

    issue_count = (
        len(phpcs_issues)
        + len(phpstan_issues)
        + len(rector_issues)
        + len(vendor_phpcs_issues)
        + len(object_manager_issues)
        + len(core_overrides_issues)
        + len(dangling_references_issues)
        + len(legacy_schema_issues)
    )
    issues = (
        _cap(phpcs_issues)
        + _cap(phpstan_issues)
        + _cap(rector_issues)
        + _cap(vendor_phpcs_issues)
        + _cap(object_manager_issues)
        + _cap(core_overrides_issues)
        + _cap(dangling_references_issues)
        + _cap(legacy_schema_issues)
    )

    return ModuleRiskResult(
        phpcs=phpcs_run,
        phpstan=phpstan_run,
        rector=rector_run,
        vendor_phpcs=vendor_phpcs_run,
        vendor_packages=tuple(str(p.relative_to(project_path)) for p in vendor_packages),
        object_manager_misuse=object_manager_run,
        core_overrides=core_overrides_run,
        dangling_references=dangling_references_run,
        legacy_schema=legacy_schema_run,
        issue_count=issue_count,
        issues=issues,
    )
