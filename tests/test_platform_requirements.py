import json
import subprocess
import sys

from mcp_magento_audit import _process
from mcp_magento_audit import platform_requirements as pr


def test_run_invokes_real_subprocess(tmp_path):
    result = pr._run([sys.executable, "-c", "print('ok')"], tmp_path)

    assert result.returncode == 0
    assert "ok" in result.stdout


def _report(entries: list) -> str:
    return json.dumps(entries)


def test_no_composer_lock_is_not_scanned(tmp_path):
    result = pr.check(tmp_path)

    assert result.scanned is False
    assert "composer.lock" in result.reason
    assert result.failed_count == 0


def test_missing_composer_binary_is_not_scanned(tmp_path, monkeypatch):
    (tmp_path / "composer.lock").write_text("{}")
    monkeypatch.setattr(_process.shutil, "which", lambda name: None)

    result = pr.check(tmp_path)

    assert result.scanned is False
    assert "composer not found" in result.reason


def test_satisfied_requirements_are_not_reported(tmp_path, monkeypatch):
    (tmp_path / "composer.lock").write_text("{}")
    monkeypatch.setattr(_process.shutil, "which", lambda name: "/usr/local/bin/composer")

    entries = [
        {
            "name": "php",
            "version": "8.3.0",
            "status": "success",
            "failed_requirement": None,
            "provider": None,
        }
    ]

    def fake_run(args, cwd):
        return subprocess.CompletedProcess(args, 0, stdout=_report(entries), stderr="")

    monkeypatch.setattr(pr, "_run", fake_run)

    result = pr.check(tmp_path)

    assert result.scanned is True
    assert result.failed_count == 0
    assert result.failed == ()


def test_missing_extension_is_reported(tmp_path, monkeypatch):
    (tmp_path / "composer.lock").write_text("{}")
    monkeypatch.setattr(_process.shutil, "which", lambda name: "/usr/local/bin/composer")

    entries = [
        {
            "name": "ext-intl",
            "version": "n/a",
            "status": "missing",
            "failed_requirement": {
                "source": "magento/module-catalog",
                "type": "requires",
                "target": "ext-intl",
                "constraint": "*",
            },
            "provider": None,
        }
    ]

    def fake_run(args, cwd):
        # check-platform-reqs exits non-zero when something failed, but
        # still reports a full, valid JSON report on stdout — this must be
        # parsed from a non-zero exit the same as a zero one.
        return subprocess.CompletedProcess(args, 2, stdout=_report(entries), stderr="")

    monkeypatch.setattr(pr, "_run", fake_run)

    result = pr.check(tmp_path)

    assert result.scanned is True
    assert result.failed_count == 1
    failed = result.failed[0]
    assert failed.name == "ext-intl"
    assert failed.status == "missing"
    assert failed.required_by == "magento/module-catalog"
    assert failed.constraint == "*"


def test_invalid_report_is_not_scanned(tmp_path, monkeypatch):
    (tmp_path / "composer.lock").write_text("{}")
    monkeypatch.setattr(_process.shutil, "which", lambda name: "/usr/local/bin/composer")

    def fake_run(args, cwd):
        return subprocess.CompletedProcess(args, 255, stdout="", stderr="composer: command failed")

    monkeypatch.setattr(pr, "_run", fake_run)

    result = pr.check(tmp_path)

    assert result.scanned is False
    assert "command failed" in result.reason


def test_timeout_is_not_scanned(tmp_path, monkeypatch):
    (tmp_path / "composer.lock").write_text("{}")
    monkeypatch.setattr(_process.shutil, "which", lambda name: "/usr/local/bin/composer")

    def fake_run(args, cwd):
        raise subprocess.TimeoutExpired(cmd=args, timeout=pr.TIMEOUT_SECONDS)

    monkeypatch.setattr(pr, "_run", fake_run)

    result = pr.check(tmp_path)

    assert result.scanned is False
    assert "could not run composer check-platform-reqs" in result.reason


def test_oserror_is_not_scanned(tmp_path, monkeypatch):
    (tmp_path / "composer.lock").write_text("{}")
    monkeypatch.setattr(_process.shutil, "which", lambda name: "/usr/local/bin/composer")

    def fake_run(args, cwd):
        raise OSError("exec format error")

    monkeypatch.setattr(pr, "_run", fake_run)

    result = pr.check(tmp_path)

    assert result.scanned is False
    assert "could not run composer check-platform-reqs" in result.reason


def test_failed_requirements_beyond_cap_are_truncated_but_count_is_true_total(
    tmp_path, monkeypatch
):
    (tmp_path / "composer.lock").write_text("{}")
    monkeypatch.setattr(_process.shutil, "which", lambda name: "/usr/local/bin/composer")

    entries = [
        {
            "name": f"ext-missing{i}",
            "version": "n/a",
            "status": "missing",
            "failed_requirement": {
                "source": "__root__",
                "type": "requires",
                "target": f"ext-missing{i}",
                "constraint": "*",
            },
            "provider": None,
        }
        for i in range(pr.MAX_STORED_REQUIREMENTS + 5)
    ]

    def fake_run(args, cwd):
        return subprocess.CompletedProcess(args, 2, stdout=_report(entries), stderr="")

    monkeypatch.setattr(pr, "_run", fake_run)

    result = pr.check(tmp_path)

    assert result.failed_count == pr.MAX_STORED_REQUIREMENTS + 5
    assert len(result.failed) == pr.MAX_STORED_REQUIREMENTS
