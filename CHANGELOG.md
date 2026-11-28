# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/) (pre-1.0:
a minor bump means new features, a patch means fixes only — no stability
guarantee yet on the exact JSON shape of tool results).

## [0.5.0] - 2026-11-28

### Added
- Five new tools, each shelling out to (or reading data from) the same real
  tool/format it reports on, never reimplementing it:
  - `check_platform_requirements` — `composer check-platform-reqs`: whether the
    PHP binary/extensions actually visible to `composer` right now satisfy
    every installed package's platform requirement, independent of
    `check_updates`'s declared-version comparison (which never inspects
    extensions at all).
  - `list_package_licenses` — `composer licenses`: the declared license of
    every installed package, raw decision-support data, not a compliance
    verdict.
  - `audit_composer_patches` — pure JSON parsing of `extra.patches`/
    `extra.patches-file` (the `cweagans/composer-patches`/`vaimo/composer-
    patches` convention): a real, concrete upgrade blocker invisible to
    `composer.lock`/`audit_security`/`check_outdated_packages`.
  - `check_vcs_credential_exposure` — `git ls-files` plus two deliberately
    narrow, high-confidence patterns (an AWS access key ID, a PEM private key
    header) over tracked `app/code` files, plus a direct check for
    `app/etc/env.php` being tracked at all. Not a generic secret scanner —
    only these two patterns, to hold the same near-zero false-positive bar
    every other check here does.
  - `fetch_release_notes_range` — release notes for every Magento version
    strictly after `from_version` up to `to_version`, not just the final tag,
    reading the real intermediate-version list from GitHub's own releases
    listing (patch releases like `2.4.4-p1` don't fit a guessable numbering
    scheme) instead of guessing one. Verified against the real
    `magento/magento2` releases listing; patch-level sorting handles
    `2.4.4-p9` < `2.4.4-p10` correctly, unlike a plain string sort.
- `scan_module_risk`: `legacy_schema` — an 8th check flagging `app/code`
  modules still using `Setup/InstallSchema.php`/`Setup/UpgradeSchema.php`
  instead of declarative `etc/db_schema.xml` (deprecated since Magento 2.3).
  `severity="warning"`, informational only — unlike the other checks in this
  file, not yet empirically verified against a real Magento core checkout for
  its false-positive rate (none was available when this was built); flagged
  rather than silently assumed solid.
- CI: `CodeQL`, `Dependency Review` (blocks a PR introducing a dependency with
  a known CVE or a GPL/AGPL license — a PR-time gate, not a duplicate of
  `pip-audit`'s own scheduled scan), `Actionlint`, `Typos`, `Markdownlint`
  (non-blocking first pass), a `Link Check` (also on a weekly cron, to catch
  link rot with no doc change at all), a weekly `OpenSSF Scorecard` run (feeds
  the new README badge), and `Dependabot` (`pip`/`github-actions`/`docker`,
  with auto-merge for patch/minor bumps once CI is green). A published GitHub
  Release now gets a Sigstore-signed source archive attached automatically
  (keyless `cosign`, no stored private key).
- Fuzz testing (`atheris` via ClusterFuzzLite, `.clusterfuzzlite/` +
  `cifuzz.yml`) for `scan_module_risk`'s PHP-class/XML/GraphQL-schema parsers
  and `composer_semver.satisfies` — all of them read data that ultimately
  comes from a scanned project's own `vendor/`/`app/code` (including
  third-party extensions never written by this project's author) or a
  package's own `composer.json`, so it's untrusted input, not just test
  fixtures.

### Fixed
- A real ReDoS in `scan_module_risk`'s comment/string-blanking regex,
  found while building the fuzz harnesses above, before a single CI run: a
  ~40KB adversarial `.php` file (mostly alternating double-quote/backslash
  characters with no real closing quote) took ~9s to process, because the
  regex engine retried the same failed string-match from scratch at every
  quote character. Replaced with a linear-scan tokenizer, verified
  byte-identical to the old regex's output on 50,000 randomly generated
  well-formed samples.
- `composer_semver._parse_version` let a bare `ValueError` (CPython's
  integer-string-length safety limit tripping on an absurdly long digit
  version string) escape instead of the documented `ConstraintError`, which
  `updates.check` — and by extension `check_updates`/`build_upgrade_plan` —
  only catches that one. Also found by the same fuzzing work.
- `scan_module_risk`'s `ObjectManager::getInstance()` regex scan now strips
  comments/string literals first (reusing the same logic `_declared_classes`
  already had), so `// ObjectManager::getInstance()` in a comment or a string
  literal mentioning it no longer gets flagged. `enum` (PHP 8.1+) is now
  recognized as a class declaration — an `enum` in `app/code` used to be
  invisible to `dangling_references`, so a legitimate reference to it from
  `di.xml`/GraphQL was a false positive.
- `core_overrides` issues now report the real line number of the redeclared
  class instead of a hardcoded `1`.
- `scan_module_risk`'s `ThreadPoolExecutor` sizing now has headroom (and a
  comment) documented against the number of tasks it submits — two of those
  tasks block on futures submitted to the same pool, so an undersized pool
  risks a silent deadlock if a future check is added without noticing.

### Changed
- `scan_module_risk`'s `core_overrides` and `dangling_references` checks used
  to each independently walk and regex-parse every `.php`/`.xml` file under a
  project's `vendor/`/`app/code`; they now share one scan. `build_upgrade_plan`
  also no longer makes `scan_module_risk` re-read/re-parse
  `composer.json`/`composer.lock` it had already loaded. No behavior change,
  confirmed by the full existing test suite — purely fewer redundant file
  reads on a large project.

## [0.4.0] - 2026-10-18

### Changed
- **Breaking:** renamed 6 of the 8 exposed MCP tool names to a consistent `verb_noun` pattern,
  matching `check_updates`/`fetch_release_notes` (the two that already were):
  `project_status` → `get_project_status`, `module_risk` → `scan_module_risk`,
  `security_audit` → `audit_security`, `outdated_packages` → `check_outdated_packages`,
  `upgrade_plan` → `build_upgrade_plan`, `fleet_overview` → `build_fleet_overview`. Flagged by
  Glama's TDQS "Naming Consistency" check (4/5, "minor stylistic deviation") — low-risk to fix
  now, before this had any real adoption to break. The underlying Python modules/functions
  (`module_risk.py`, `security_audit.py`, etc.) are unchanged; only the `@server.tool` name
  changed, verified end-to-end against a real Docker build's `tools/list` response. Anyone who
  configured the old tool names in an MCP client needs to update them.

## [0.3.1] - 2026-10-18

### Fixed
- Every tool's `path`/`target_php`/`target_magento`/`version`/`paths` parameter now carries a
  real description (`Annotated[str, Field(description=...)]`) instead of a bare, undocumented
  type — found via Glama's per-tool Tool Definition Quality Score, which flagged `project_status`
  at a B (3.4/5.0) with "0% schema description coverage" while every other tool scored A.
  `pydantic` added as an explicit dependency (was already transitive via `mcp`, but this is the
  first place this project's own code imports it).
- `project_status`'s description now explicitly frames it as the fast, composer-only overview
  to call before `check_updates`/`module_risk`/`upgrade_plan` — TDQS's own stated gap was "no
  mention of the alternatives... or when one should be preferred over this one."

## [0.3.0] - 2026-10-17

### Added
- `module_risk`: `dangling_references` — a 7th check flagging `app/code`'s own
  `di.xml` (`preference`/`plugin`), `events.xml` (`observer`), `crontab.xml` (`job`),
  layout XML (`block`/`uiComponent`), `indexer.xml`, and `schema.graphqls`
  (`@resolver`) naming a PHP class that doesn't resolve to any known class/interface
  or `virtualType` — invisible to phpcs/phpstan/rector, since none of them analyze
  XML. Verified empirically against a real Magento core checkout (~5100 references
  checked, true noise rate ≈0%). `severity="warning"`, not an `upgrade_plan` blocker.
- `MCP_MAGENTO_AUDIT_EXEC_PREFIX` env var wraps every subprocess call (phpcs/
  phpstan/rector/composer) in a command that runs it inside a dev container instead
  — e.g. `ddev exec --` or `docker compose exec -T app` — for projects whose
  PHP/Composer only exist inside Docker/DDEV/Warden/Lando, not on the host this MCP
  server runs on. Host-absolute paths are rewritten relative to the project root
  first (relies on the usual bind-mount layout), and `composer` resolves against
  the container's own `PATH` under a prefix. Verified against a real Docker
  container, not just mocked.
- `fetch_release_notes`'s GitHub API call now sends `Authorization: Bearer` when
  `GITHUB_TOKEN`/`GH_TOKEN` is set, raising the unauthenticated 60/hour rate limit
  to 5000/hour.

### Fixed
- Restored `docs/adr/0001-language-and-sdk.md`, accidentally deleted in an earlier
  commit despite being referenced by README.md/CONTRIBUTING.md.

## [0.2.0] - 2026-10-17

### Added
- `security_audit`: every installed package in `composer.lock` (core, third-party
  `vendor/`, dev dependencies — not just `app/code`) checked against known advisories
  via `composer audit`. Wired into `upgrade_plan` as blockers.
- `outdated_packages`: every installed package checked against `composer outdated` for
  a newer available version — a staleness signal independent of CVEs or target-version
  compatibility. Informational in `upgrade_plan`, not a blocker.
- `fleet_overview`: triages many project directories at once against a target
  PHP/Magento version ("which of these N stores can be upgraded today").
- `module_risk`: `vendor_phpcs` — scans third-party (non-`magento/*`) `vendor/`
  packages of type `magento2-module` with `phpcs` for coding-standard issues.
  Vendor-scope issues are informational only, excluded from `upgrade_plan`'s blockers.
- `module_risk`: `object_manager_misuse` — flags `ObjectManager::getInstance()` calls
  in `app/code`'s `.php`/`.phtml` files (not limited to `.phtml`, unlike the Magento
  coding standard's own sniff).
- `module_risk`: `core_overrides` — flags `app/code` classes that redeclare a
  `vendor/magento/*` class under the same fully-qualified name (a copy-pasted core
  file). `severity="error"`, so this becomes an `upgrade_plan` blocker.
- `scripts/bump_version.py` to script the version-bump process across
  `pyproject.toml` and `server.json` together.
- Widened the `ruff` ruleset with `RUF` and `PERF`.

### Fixed
- `Project.magento_version` returned `null` for Magento-core-monorepo-style
  checkouts (no `magento/product-*-edition` dependency); now falls back to the
  project's own `composer.json` name/version for `magento/magento2ce`/`magento2ee`.
- Path traversal in `vendor_phpcs`'s module discovery: a crafted package name in
  `composer.lock` (e.g. containing `..`) could resolve outside `vendor/` and get
  scanned, leaking directory-existence/lint output for an attacker-chosen path.
- `core_overrides` false positives: PHP anonymous-class syntax
  (`new class extends Foo`) and class names mentioned only in a comment or string
  literal were mistaken for real declarations.
- Lost-update race in `cache.py` under concurrent callers: `fleet_overview`'s
  thread pool could race `php_requirement_for_magento`'s/`release_notes_for_version`'s
  read-modify-write of the same cache file, silently dropping one side's update.
  Fixed with a per-file lock.
- `composer.py` only caught `FileNotFoundError`, not other `OSError`s (e.g.
  `PermissionError`), when loading a project — could crash `fleet_overview`'s
  whole batch instead of reporting just the one bad project.
- Deduplicated near-identical composer-shelling logic between `security_audit`
  and `outdated_packages` into a shared `_process.run_composer_json()` helper.
- `module_risk`'s 6 checks (`phpcs`/`phpstan`/`rector`/`vendor_phpcs`/
  `object_manager_misuse`/`core_overrides`) now run concurrently instead of
  strictly sequentially.

### Declined
Three `module_risk` detection ideas were investigated and declined after checking
them empirically against a real Magento core checkout, each with too high a
false-positive rate to be worth building: admin-controller `_isAllowed()` checks,
empty-catch/discouraged-debug-call checks (mostly already covered by `phpcs`), and
`module.xml` `<sequence>` completeness checks. See `ROADMAP.md` for the evidence.

## [0.1.1] - 2026-10-17

Adds the `mcp-name` ownership marker to the README for MCP Registry publishing.
No functional changes.

## [0.1.0] - 2026-10-17

First published release. All five planned MCP tools are working: `project_status`,
`check_updates`, `module_risk`, `fetch_release_notes`, `upgrade_plan`.
