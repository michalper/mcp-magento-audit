import subprocess

from mcp_magento_audit import credential_exposure as ce


def test_run_git_invokes_real_subprocess(tmp_path):
    result = ce._run_git(["--version"], tmp_path)

    assert result.returncode == 0
    assert "git version" in result.stdout


def test_not_a_git_repo_is_not_scanned(tmp_path):
    result = ce.check(tmp_path)

    assert result.scanned is False
    assert "not a git repository" in result.reason
    assert result.finding_count == 0


def test_git_ls_files_failure_is_not_scanned(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()

    def fake_run_git(args, cwd):
        raise OSError("git not installed")

    monkeypatch.setattr(ce, "_run_git", fake_run_git)

    result = ce.check(tmp_path)

    assert result.scanned is False
    assert "git ls-files" in result.reason


def test_git_ls_files_nonzero_exit_is_not_scanned(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()

    def fake_run_git(args, cwd):
        return subprocess.CompletedProcess(args, 128, stdout="", stderr="not a git repository")

    monkeypatch.setattr(ce, "_run_git", fake_run_git)

    result = ce.check(tmp_path)

    assert result.scanned is False
    assert "git ls-files" in result.reason


def test_clean_repo_reports_nothing(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    (tmp_path / "app" / "code" / "Acme").mkdir(parents=True)
    (tmp_path / "app" / "code" / "Acme" / "Clean.php").write_text("<?php\nclass Clean {}\n")

    def fake_run_git(args, cwd):
        return subprocess.CompletedProcess(args, 0, stdout="app/code/Acme/Clean.php\n", stderr="")

    monkeypatch.setattr(ce, "_run_git", fake_run_git)

    result = ce.check(tmp_path)

    assert result.scanned is True
    assert result.finding_count == 0
    assert result.findings == ()


def test_tracked_env_php_is_flagged(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()

    def fake_run_git(args, cwd):
        return subprocess.CompletedProcess(args, 0, stdout="app/etc/env.php\n", stderr="")

    monkeypatch.setattr(ce, "_run_git", fake_run_git)

    result = ce.check(tmp_path)

    assert result.scanned is True
    assert result.finding_count == 1
    assert result.findings[0].kind == "tracked_env_php"
    assert result.findings[0].file == "app/etc/env.php"


def test_tracked_but_missing_app_code_file_is_skipped(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    (tmp_path / "app" / "code").mkdir(parents=True)

    def fake_run_git(args, cwd):
        # git ls-files can list a file that's tracked but no longer present
        # in the working tree (e.g. deleted without `git rm`).
        return subprocess.CompletedProcess(
            args, 0, stdout="app/code/Acme/Module/Deleted.php\n", stderr=""
        )

    monkeypatch.setattr(ce, "_run_git", fake_run_git)

    result = ce.check(tmp_path)

    assert result.scanned is True
    assert result.finding_count == 0


def test_aws_access_key_in_tracked_app_code_file_is_flagged(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    module_dir = tmp_path / "app" / "code" / "Acme" / "Module"
    module_dir.mkdir(parents=True)
    (module_dir / "Config.php").write_text("<?php\n$key = 'AKIAABCDEFGHIJKLMNOP';\n")

    def fake_run_git(args, cwd):
        return subprocess.CompletedProcess(
            args, 0, stdout="app/code/Acme/Module/Config.php\n", stderr=""
        )

    monkeypatch.setattr(ce, "_run_git", fake_run_git)

    result = ce.check(tmp_path)

    assert result.scanned is True
    assert result.finding_count == 1
    finding = result.findings[0]
    assert finding.kind == "aws_access_key"
    assert finding.line == 2


def test_pem_private_key_in_tracked_app_code_file_is_flagged(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    module_dir = tmp_path / "app" / "code" / "Acme" / "Module"
    module_dir.mkdir(parents=True)
    (module_dir / "key.php").write_text(
        "<?php\n$key = <<<KEY\n-----BEGIN RSA PRIVATE KEY-----\nabc\nKEY;\n"
    )

    def fake_run_git(args, cwd):
        return subprocess.CompletedProcess(
            args, 0, stdout="app/code/Acme/Module/key.php\n", stderr=""
        )

    monkeypatch.setattr(ce, "_run_git", fake_run_git)

    result = ce.check(tmp_path)

    assert result.scanned is True
    assert result.finding_count == 1
    assert result.findings[0].kind == "pem_private_key"


def test_tracked_files_outside_app_code_are_not_scanned_for_secrets(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    (tmp_path / "vendor" / "acme" / "module").mkdir(parents=True)
    (tmp_path / "vendor" / "acme" / "module" / "Key.php").write_text(
        "<?php\n$key = 'AKIAABCDEFGHIJKLMNOP';\n"
    )

    def fake_run_git(args, cwd):
        return subprocess.CompletedProcess(
            args, 0, stdout="vendor/acme/module/Key.php\n", stderr=""
        )

    monkeypatch.setattr(ce, "_run_git", fake_run_git)

    result = ce.check(tmp_path)

    assert result.scanned is True
    assert result.finding_count == 0


def test_findings_beyond_cap_are_truncated_but_count_is_true_total(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    module_dir = tmp_path / "app" / "code" / "Acme" / "Module"
    module_dir.mkdir(parents=True)
    tracked_lines = []
    for i in range(ce.MAX_STORED_FINDINGS + 5):
        file_path = module_dir / f"Config{i}.php"
        file_path.write_text(f"<?php\n$key{i} = 'AKIAABCDEFGHIJKLMNOP';\n")
        tracked_lines.append(f"app/code/Acme/Module/Config{i}.php")

    def fake_run_git(args, cwd):
        stdout = "\n".join(tracked_lines) + "\n"
        return subprocess.CompletedProcess(args, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(ce, "_run_git", fake_run_git)

    result = ce.check(tmp_path)

    assert result.finding_count == ce.MAX_STORED_FINDINGS + 5
    assert len(result.findings) == ce.MAX_STORED_FINDINGS
