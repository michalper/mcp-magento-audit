import json
import subprocess
import sys

from mcp_magento_audit import _process
from mcp_magento_audit import package_licenses as pl


def test_run_invokes_real_subprocess(tmp_path):
    result = pl._run([sys.executable, "-c", "print('ok')"], tmp_path)

    assert result.returncode == 0
    assert "ok" in result.stdout


def _report(dependencies: dict) -> str:
    return json.dumps({"name": "__root__", "version": "1.0.0", "dependencies": dependencies})


def test_no_composer_lock_is_not_scanned(tmp_path):
    result = pl.check(tmp_path)

    assert result.scanned is False
    assert "composer.lock" in result.reason
    assert result.package_count == 0


def test_missing_composer_binary_is_not_scanned(tmp_path, monkeypatch):
    (tmp_path / "composer.lock").write_text("{}")
    monkeypatch.setattr(_process.shutil, "which", lambda name: None)

    result = pl.check(tmp_path)

    assert result.scanned is False
    assert "composer not found" in result.reason


def test_licenses_are_parsed(tmp_path, monkeypatch):
    (tmp_path / "composer.lock").write_text("{}")
    monkeypatch.setattr(_process.shutil, "which", lambda name: "/usr/local/bin/composer")

    dependencies = {
        "monolog/monolog": {"version": "2.11.1", "license": ["MIT"]},
        "some/dual-licensed": {"version": "1.0.0", "license": ["MIT", "Apache-2.0"]},
    }

    def fake_run(args, cwd):
        return subprocess.CompletedProcess(args, 0, stdout=_report(dependencies), stderr="")

    monkeypatch.setattr(pl, "_run", fake_run)

    result = pl.check(tmp_path)

    assert result.scanned is True
    assert result.package_count == 2
    by_name = {p.package: p for p in result.packages}
    assert by_name["monolog/monolog"].version == "2.11.1"
    assert by_name["monolog/monolog"].licenses == ("MIT",)
    assert by_name["some/dual-licensed"].licenses == ("MIT", "Apache-2.0")


def test_invalid_report_is_not_scanned(tmp_path, monkeypatch):
    (tmp_path / "composer.lock").write_text("{}")
    monkeypatch.setattr(_process.shutil, "which", lambda name: "/usr/local/bin/composer")

    def fake_run(args, cwd):
        return subprocess.CompletedProcess(args, 255, stdout="", stderr="composer: command failed")

    monkeypatch.setattr(pl, "_run", fake_run)

    result = pl.check(tmp_path)

    assert result.scanned is False
    assert "command failed" in result.reason


def test_timeout_is_not_scanned(tmp_path, monkeypatch):
    (tmp_path / "composer.lock").write_text("{}")
    monkeypatch.setattr(_process.shutil, "which", lambda name: "/usr/local/bin/composer")

    def fake_run(args, cwd):
        raise subprocess.TimeoutExpired(cmd=args, timeout=pl.TIMEOUT_SECONDS)

    monkeypatch.setattr(pl, "_run", fake_run)

    result = pl.check(tmp_path)

    assert result.scanned is False
    assert "could not run composer licenses" in result.reason


def test_oserror_is_not_scanned(tmp_path, monkeypatch):
    (tmp_path / "composer.lock").write_text("{}")
    monkeypatch.setattr(_process.shutil, "which", lambda name: "/usr/local/bin/composer")

    def fake_run(args, cwd):
        raise OSError("exec format error")

    monkeypatch.setattr(pl, "_run", fake_run)

    result = pl.check(tmp_path)

    assert result.scanned is False
    assert "could not run composer licenses" in result.reason


def test_packages_beyond_cap_are_truncated_but_count_is_true_total(tmp_path, monkeypatch):
    (tmp_path / "composer.lock").write_text("{}")
    monkeypatch.setattr(_process.shutil, "which", lambda name: "/usr/local/bin/composer")

    dependencies = {
        f"vendor/module{i}": {"version": "1.0.0", "license": ["MIT"]}
        for i in range(pl.MAX_STORED_PACKAGES + 5)
    }

    def fake_run(args, cwd):
        return subprocess.CompletedProcess(args, 0, stdout=_report(dependencies), stderr="")

    monkeypatch.setattr(pl, "_run", fake_run)

    result = pl.check(tmp_path)

    assert result.package_count == pl.MAX_STORED_PACKAGES + 5
    assert len(result.packages) == pl.MAX_STORED_PACKAGES
