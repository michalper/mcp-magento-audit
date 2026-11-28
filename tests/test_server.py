import importlib
import runpy
from importlib.metadata import PackageNotFoundError
from pathlib import Path

from mcp.server.mcpserver import MCPServer

from mcp_magento_audit.magento_versions import PhpRequirement
from mcp_magento_audit.outdated_packages import OutdatedPackagesResult
from mcp_magento_audit.release_notes import ReleaseNotes, ReleaseNotesRange
from mcp_magento_audit.security_audit import SecurityAuditResult
from mcp_magento_audit.server import (
    check_updates,
    composer_patches,
    fetch_release_notes,
    fetch_release_notes_range,
    fleet_overview,
    module_risk,
    outdated_packages,
    package_licenses,
    platform_requirements,
    project_status,
    security_audit,
    upgrade_plan,
    vcs_credential_exposure,
)

STORE = str(Path(__file__).parent / "fixtures" / "store")


def test_project_status_full_result():
    result = project_status(STORE)
    assert result["magento_version"] == "2.4.7"
    assert result["package_count"] == 3
    assert result["abandoned"] == ["legacy/module"]


def test_invalid_path_returns_error_not_exception():
    assert "error" in project_status("/no/such/directory")


def test_check_updates_full_result(monkeypatch):
    requirement = PhpRequirement(php_requirement="~8.1.0||~8.2.0||~8.3.0", source="hardcoded")
    monkeypatch.setattr(
        "mcp_magento_audit.updates.php_requirement_for_magento", lambda version: requirement
    )

    result = check_updates(STORE, target_php="8.3", target_magento="2.4.7")

    assert result["php_data_source"] == "hardcoded"
    verdicts = {p["package"]: p["verdict"] for p in result["packages"]}
    assert verdicts["magento/product-community-edition"] == "ok"
    assert verdicts["legacy/module"] == "blocks"
    assert result["code_compatibility"]["checked"] is True


def test_check_updates_invalid_path_returns_error_not_exception():
    assert "error" in check_updates("/no/such/directory", target_php="8.3", target_magento="2.4.7")


def test_security_audit_invalid_path_returns_error_not_exception():
    assert "error" in security_audit("/no/such/directory")


def test_security_audit_without_composer_lock_is_not_scanned(tmp_path):
    result = security_audit(str(tmp_path))

    assert result["scanned"] is False
    assert "composer.lock" in result["reason"]


def test_outdated_packages_invalid_path_returns_error_not_exception():
    assert "error" in outdated_packages("/no/such/directory")


def test_outdated_packages_without_composer_lock_is_not_scanned(tmp_path):
    result = outdated_packages(str(tmp_path))

    assert result["scanned"] is False
    assert "composer.lock" in result["reason"]


def test_module_risk_invalid_path_returns_error_not_exception():
    assert "error" in module_risk("/no/such/directory")


def test_module_risk_full_result():
    result = module_risk(STORE)

    assert result["issue_count"] == 0
    assert result["phpcs"]["scanned"] is True
    assert result["phpstan"]["scanned"] is False


def test_upgrade_plan_invalid_path_returns_error_not_exception():
    assert "error" in upgrade_plan("/no/such/directory", target_php="8.3", target_magento="2.4.7")


def test_upgrade_plan_full_result(monkeypatch):
    requirement = PhpRequirement(php_requirement="~8.1.0||~8.2.0||~8.3.0", source="hardcoded")
    monkeypatch.setattr(
        "mcp_magento_audit.updates.php_requirement_for_magento", lambda version: requirement
    )
    monkeypatch.setattr(
        "mcp_magento_audit.upgrade_plan.release_notes_for_version",
        lambda version: ReleaseNotes(False, "unavailable", None, None, None, "stubbed"),
    )
    monkeypatch.setattr(
        "mcp_magento_audit.upgrade_plan.audit_security",
        lambda path: SecurityAuditResult(True, None, 0, ()),
    )
    monkeypatch.setattr(
        "mcp_magento_audit.upgrade_plan.check_outdated",
        lambda path: OutdatedPackagesResult(True, None, 0, ()),
    )

    result = upgrade_plan(STORE, target_php="8.3", target_magento="2.4.7")

    assert result["ready"] is False
    composer_blockers = [b for b in result["blockers"] if b["source"] == "composer"]
    assert composer_blockers[0]["description"] == "legacy/module"


def test_fetch_release_notes_full_result(monkeypatch):
    notes = ReleaseNotes(
        found=True,
        source="live",
        url="https://example.test/release",
        published_at="2024-04-09T00:00:00Z",
        notes="Magento Release 2.4.7",
        reason=None,
    )
    monkeypatch.setattr("mcp_magento_audit.server.release_notes_for_version", lambda version: notes)

    result = fetch_release_notes("2.4.7")

    assert result["found"] is True
    assert result["source"] == "live"


def test_platform_requirements_invalid_path_returns_error_not_exception():
    assert "error" in platform_requirements("/no/such/directory")


def test_platform_requirements_without_composer_lock_is_not_scanned(tmp_path):
    result = platform_requirements(str(tmp_path))

    assert result["scanned"] is False
    assert "composer.lock" in result["reason"]


def test_package_licenses_invalid_path_returns_error_not_exception():
    assert "error" in package_licenses("/no/such/directory")


def test_package_licenses_without_composer_lock_is_not_scanned(tmp_path):
    result = package_licenses(str(tmp_path))

    assert result["scanned"] is False
    assert "composer.lock" in result["reason"]


def test_composer_patches_invalid_path_returns_error_not_exception():
    assert "error" in composer_patches("/no/such/directory")


def test_composer_patches_without_composer_json_is_not_scanned(tmp_path):
    result = composer_patches(str(tmp_path))

    assert result["scanned"] is False
    assert "composer.json" in result["reason"]


def test_vcs_credential_exposure_invalid_path_returns_error_not_exception():
    assert "error" in vcs_credential_exposure("/no/such/directory")


def test_vcs_credential_exposure_without_git_repo_is_not_scanned(tmp_path):
    result = vcs_credential_exposure(str(tmp_path))

    assert result["scanned"] is False
    assert "not a git repository" in result["reason"]


def test_fetch_release_notes_range_full_result(monkeypatch):
    range_result = ReleaseNotesRange(
        from_version="2.4.4",
        to_version="2.4.5",
        listed=True,
        reason=None,
        versions=("2.4.4-p1", "2.4.5"),
        truncated=False,
        releases=(
            ReleaseNotes(True, "live", "https://example.test/p1", None, None, None),
            ReleaseNotes(True, "live", "https://example.test/2.4.5", None, None, None),
        ),
    )
    monkeypatch.setattr(
        "mcp_magento_audit.server.release_notes_for_range",
        lambda from_version, to_version: range_result,
    )

    result = fetch_release_notes_range("2.4.4", "2.4.5")

    assert result["listed"] is True
    assert result["versions"] == ("2.4.4-p1", "2.4.5")
    assert len(result["releases"]) == 2


def test_fleet_overview_reports_each_project(monkeypatch):
    requirement = PhpRequirement(php_requirement="~8.1.0||~8.2.0||~8.3.0", source="hardcoded")
    monkeypatch.setattr(
        "mcp_magento_audit.updates.php_requirement_for_magento", lambda version: requirement
    )

    result = fleet_overview([STORE, "/no/such/directory"], target_php="8.3", target_magento="2.4.7")

    assert result["total"] == 2
    assert result["loaded"] == 1
    assert result["errored"] == 1
    assert result["blocked"] == 1


def test_version_falls_back_to_empty_string_when_package_not_installed(monkeypatch):
    import mcp_magento_audit.server as server_module

    def fake_version(name):
        raise PackageNotFoundError(name)

    monkeypatch.setattr("importlib.metadata.version", fake_version)
    try:
        importlib.reload(server_module)
        assert server_module._VERSION == ""
    finally:
        importlib.reload(server_module)


def test_main_runs_the_server_over_stdio(monkeypatch):
    calls = {}

    def fake_run(self, transport=None):
        calls["transport"] = transport

    monkeypatch.setattr(MCPServer, "run", fake_run)

    runpy.run_module("mcp_magento_audit.server", run_name="__main__")

    assert calls["transport"] == "stdio"
