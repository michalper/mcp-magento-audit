import json
import subprocess
import sys
import time
from pathlib import Path

from mcp_magento_audit import module_risk as mr


def test_run_invokes_real_subprocess(tmp_path):
    result = mr._run([sys.executable, "-c", "print('ok')"], tmp_path)

    assert result.returncode == 0
    assert "ok" in result.stdout


def test_run_vendor_invokes_real_subprocess(tmp_path):
    result = mr._run_vendor([sys.executable, "-c", "print('ok')"], tmp_path)

    assert result.returncode == 0
    assert "ok" in result.stdout


def test_relative_falls_back_to_original_path_outside_project(tmp_path):
    outside = "/completely/unrelated/path.php"

    assert mr._relative(outside, tmp_path) == outside


def _touch_binary(project_path, relative):
    binary = project_path / relative
    binary.parent.mkdir(parents=True, exist_ok=True)
    binary.touch()
    return binary


def _report(entries: dict) -> str:
    return json.dumps({"files": entries})


def _write_composer(tmp_path, packages: list[dict]) -> None:
    (tmp_path / "composer.json").write_text(json.dumps({"require": {}}))
    (tmp_path / "composer.lock").write_text(json.dumps({"packages": packages}))


def test_no_app_code_and_no_config_skips_both_tools(tmp_path):
    result = mr.scan(tmp_path)

    assert result.phpcs.scanned is True
    assert result.phpcs.target == "app/code"
    assert result.phpstan.scanned is False
    assert "phpstan.neon" in result.phpstan.reason
    assert result.issue_count == 0


def test_missing_phpcs_binary_is_not_scanned(tmp_path):
    (tmp_path / "app" / "code").mkdir(parents=True)

    result = mr.scan(tmp_path)

    assert result.phpcs.scanned is False
    assert "vendor/bin/phpcs" in result.phpcs.reason


def test_app_code_without_own_phpcs_config_uses_magento2_standard(tmp_path, monkeypatch):
    (tmp_path / "app" / "code").mkdir(parents=True)
    _touch_binary(tmp_path, "vendor/bin/phpcs")

    captured: dict = {}

    def fake_run(args, cwd):
        if "phpstan" in args[0]:
            return subprocess.CompletedProcess(args, 0, stdout=_report({}), stderr="")
        captured["args"] = args
        file_path = tmp_path / "app" / "code" / "Vendor" / "Module" / "Model.php"
        messages = [
            {
                "message": "Class \\Foo is deprecated",
                "source": "Magento2.Legacy.DeprecatedClasses",
                "type": "ERROR",
                "line": 42,
            }
        ]
        return subprocess.CompletedProcess(
            args, 2, stdout=_report({str(file_path): {"messages": messages}}), stderr=""
        )

    monkeypatch.setattr(mr, "_run", fake_run)

    result = mr.scan(tmp_path)

    assert "--standard=Magento2" in captured["args"]
    assert result.phpcs.scanned is True
    assert result.phpcs.target == "app/code"
    phpcs_issues = [i for i in result.issues if i.tool == "phpcs"]
    assert len(phpcs_issues) == 1
    issue = phpcs_issues[0]
    assert issue.file == "app/code/Vendor/Module/Model.php"
    assert issue.severity == "error"
    assert issue.source == "Magento2.Legacy.DeprecatedClasses"
    assert issue.line == 42


def test_project_with_own_phpcs_config_is_used_as_is(tmp_path, monkeypatch):
    (tmp_path / "phpcs.xml.dist").write_text("<ruleset><rule ref='Magento2'/></ruleset>")
    _touch_binary(tmp_path, "vendor/bin/phpcs")

    captured: dict = {}

    def fake_run(args, cwd):
        if "phpstan" in args[0]:
            return subprocess.CompletedProcess(args, 0, stdout=_report({}), stderr="")
        captured["args"] = args
        return subprocess.CompletedProcess(args, 0, stdout=_report({}), stderr="")

    monkeypatch.setattr(mr, "_run", fake_run)

    result = mr.scan(tmp_path)

    assert "--standard=Magento2" not in captured["args"]
    assert result.phpcs.scanned is True
    assert result.phpcs.target == "phpcs.xml.dist"


def test_phpcs_report_with_leading_deprecation_noise_still_parses(tmp_path, monkeypatch):
    """Real-world regression: phpcs prints "DEPRECATED: Scanning CSS/JS
    files..." notices on stdout *before* the JSON report when a project's
    own ruleset still has CSS sniffs enabled (confirmed against a real
    magento-coding-standard run) — must not be mistaken for an invalid
    report."""
    (tmp_path / "phpcs.xml.dist").write_text("<ruleset><rule ref='Magento2'/></ruleset>")
    _touch_binary(tmp_path, "vendor/bin/phpcs")

    def fake_run(args, cwd):
        if "phpstan" in args[0]:
            return subprocess.CompletedProcess(args, 0, stdout=_report({}), stderr="")
        file_path = tmp_path / "Model" / "Thing.php"
        messages = [{"message": "real issue", "type": "ERROR", "line": 5}]
        noise = "DEPRECATED: Scanning CSS/JS files is deprecated.\nThe Magento2.Less.X sniff...\n"
        return subprocess.CompletedProcess(
            args, 2, stdout=noise + _report({str(file_path): {"messages": messages}}), stderr=""
        )

    monkeypatch.setattr(mr, "_run", fake_run)

    result = mr.scan(tmp_path)

    assert result.phpcs.scanned is True
    phpcs_issues = [i for i in result.issues if i.tool == "phpcs"]
    assert any(i.message == "real issue" for i in phpcs_issues)


def test_invalid_phpcs_output_is_not_scanned(tmp_path, monkeypatch):
    (tmp_path / "app" / "code").mkdir(parents=True)
    _touch_binary(tmp_path, "vendor/bin/phpcs")

    def fake_run(args, cwd):
        if "phpstan" in args[0]:
            return subprocess.CompletedProcess(args, 0, stdout=_report({}), stderr="")
        stderr = "the Magento2 coding standard is not installed"
        return subprocess.CompletedProcess(args, 3, stdout="", stderr=stderr)

    monkeypatch.setattr(mr, "_run", fake_run)

    result = mr.scan(tmp_path)

    assert result.phpcs.scanned is False
    assert "not installed" in result.phpcs.reason


def test_phpcs_execution_failure_is_not_scanned(tmp_path, monkeypatch):
    (tmp_path / "app" / "code").mkdir(parents=True)
    _touch_binary(tmp_path, "vendor/bin/phpcs")

    def fake_run(args, cwd):
        raise subprocess.TimeoutExpired(cmd=args, timeout=mr.TIMEOUT_SECONDS)

    monkeypatch.setattr(mr, "_run", fake_run)

    result = mr.scan(tmp_path)

    assert result.phpcs.scanned is False
    assert "could not run phpcs" in result.phpcs.reason
    assert result.phpstan.scanned is False


def test_phpcs_execution_oserror_is_not_scanned(tmp_path, monkeypatch):
    (tmp_path / "app" / "code").mkdir(parents=True)
    _touch_binary(tmp_path, "vendor/bin/phpcs")

    def fake_run(args, cwd):
        raise OSError("exec format error")

    monkeypatch.setattr(mr, "_run", fake_run)

    result = mr.scan(tmp_path)

    assert result.phpcs.scanned is False
    assert "could not run phpcs" in result.phpcs.reason


def test_no_phpstan_config_skips_without_guessing(tmp_path):
    _touch_binary(tmp_path, "vendor/bin/phpstan")

    result = mr.scan(tmp_path)

    assert result.phpstan.scanned is False
    assert "phpstan.neon" in result.phpstan.reason


def test_missing_phpstan_binary_is_not_scanned(tmp_path):
    (tmp_path / "phpstan.neon").write_text("parameters:\n    level: max\n")

    result = mr.scan(tmp_path)

    assert result.phpstan.scanned is False
    assert "vendor/bin/phpstan" in result.phpstan.reason


def test_phpstan_with_own_config_reports_issues(tmp_path, monkeypatch):
    (tmp_path / "phpstan.neon").write_text("parameters:\n    level: max\n")
    _touch_binary(tmp_path, "vendor/bin/phpstan")

    captured: dict = {}

    def fake_run(args, cwd):
        captured["args"] = args
        file_path = tmp_path / "Model" / "Thing.php"
        messages = [
            {
                "message": "Method Thing::bar() has invalid return type Bar.",
                "line": 10,
                "identifier": "class.notFound",
            }
        ]
        return subprocess.CompletedProcess(
            args, 1, stdout=_report({str(file_path): {"messages": messages}}), stderr=""
        )

    monkeypatch.setattr(mr, "_run", fake_run)

    result = mr.scan(tmp_path)

    assert "analyse" in captured["args"]
    assert f"--memory-limit={mr.PHPSTAN_MEMORY_LIMIT}" in captured["args"]
    assert result.phpstan.scanned is True
    assert result.phpstan.target == "phpstan.neon"
    phpstan_issues = [i for i in result.issues if i.tool == "phpstan"]
    assert len(phpstan_issues) == 1
    issue = phpstan_issues[0]
    assert issue.file == "Model/Thing.php"
    assert issue.severity == "error"
    assert issue.source == "class.notFound"
    assert issue.line == 10


def test_invalid_phpstan_output_is_not_scanned(tmp_path, monkeypatch):
    (tmp_path / "phpstan.neon").write_text("parameters:\n    level: max\n")
    _touch_binary(tmp_path, "vendor/bin/phpstan")

    def fake_run(args, cwd):
        stderr = "Fatal error: config invalid"
        return subprocess.CompletedProcess(args, 255, stdout="", stderr=stderr)

    monkeypatch.setattr(mr, "_run", fake_run)

    result = mr.scan(tmp_path)

    assert result.phpstan.scanned is False
    assert "config invalid" in result.phpstan.reason


def test_no_rector_config_skips_without_guessing(tmp_path):
    _touch_binary(tmp_path, "vendor/bin/rector")

    result = mr.scan(tmp_path)

    assert result.rector.scanned is False
    assert "rector.php" in result.rector.reason


def test_missing_rector_binary_is_not_scanned(tmp_path):
    (tmp_path / "rector.php").write_text("<?php return [];\n")

    result = mr.scan(tmp_path)

    assert result.rector.scanned is False
    assert "vendor/bin/rector" in result.rector.reason


def test_rector_uses_own_config_as_is_and_reports_warnings(tmp_path, monkeypatch):
    (tmp_path / "rector.php").write_text("<?php return [];\n")
    _touch_binary(tmp_path, "vendor/bin/rector")

    captured: dict = {}

    def fake_run(args, cwd):
        captured["args"] = args
        report = {
            "totals": {"changed_files": 1, "errors": 0},
            "file_diffs": [
                {
                    "file": "Model/Thing.php",
                    "diff": "...",
                    "changes": [{"rector": "Rector\\DeadCode\\Rector\\Foo", "line": 7}],
                }
            ],
            "changed_files": ["Model/Thing.php"],
        }
        return subprocess.CompletedProcess(args, 2, stdout=json.dumps(report), stderr="")

    monkeypatch.setattr(mr, "_run", fake_run)

    result = mr.scan(tmp_path)

    assert "--config=" not in " ".join(captured["args"])
    assert result.rector.scanned is True
    assert result.rector.target == "rector.php"
    rector_issues = [i for i in result.issues if i.tool == "rector"]
    assert len(rector_issues) == 1
    issue = rector_issues[0]
    assert issue.file == "Model/Thing.php"
    assert issue.line == 7
    assert issue.severity == "warning"
    assert issue.source == "Rector\\DeadCode\\Rector\\Foo"


def test_invalid_rector_output_is_not_scanned(tmp_path, monkeypatch):
    (tmp_path / "rector.php").write_text("<?php return [];\n")
    _touch_binary(tmp_path, "vendor/bin/rector")

    def fake_run(args, cwd):
        return subprocess.CompletedProcess(args, 255, stdout="", stderr="Fatal error: boom")

    monkeypatch.setattr(mr, "_run", fake_run)

    result = mr.scan(tmp_path)

    assert result.rector.scanned is False
    assert "boom" in result.rector.reason


def test_issues_are_capped_per_tool_but_issue_count_stays_true(tmp_path, monkeypatch):
    (tmp_path / "phpcs.xml.dist").write_text("<ruleset><rule ref='Magento2'/></ruleset>")
    _touch_binary(tmp_path, "vendor/bin/phpcs")

    total = mr.MAX_STORED_ISSUES_PER_TOOL + 10

    def fake_run(args, cwd):
        if "phpstan" in args[0]:
            return subprocess.CompletedProcess(args, 0, stdout=_report({}), stderr="")
        file_path = tmp_path / "Model" / "Thing.php"
        messages = [
            {"message": f"issue {i}", "source": "Magento2.Legacy", "type": "ERROR", "line": i}
            for i in range(total)
        ]
        return subprocess.CompletedProcess(
            args, 2, stdout=_report({str(file_path): {"messages": messages}}), stderr=""
        )

    monkeypatch.setattr(mr, "_run", fake_run)

    result = mr.scan(tmp_path)

    assert result.issue_count == total
    assert len(result.issues) == mr.MAX_STORED_ISSUES_PER_TOOL


def test_cap_keeps_errors_over_warnings(tmp_path, monkeypatch):
    (tmp_path / "phpcs.xml.dist").write_text("<ruleset><rule ref='Magento2'/></ruleset>")
    _touch_binary(tmp_path, "vendor/bin/phpcs")

    def fake_run(args, cwd):
        if "phpstan" in args[0]:
            return subprocess.CompletedProcess(args, 0, stdout=_report({}), stderr="")
        file_path = tmp_path / "Model" / "Thing.php"
        warnings = [
            {"message": f"warning {i}", "type": "WARNING", "line": i}
            for i in range(mr.MAX_STORED_ISSUES_PER_TOOL)
        ]
        errors = [{"message": "real error", "type": "ERROR", "line": 999}]
        messages = warnings + errors
        return subprocess.CompletedProcess(
            args, 2, stdout=_report({str(file_path): {"messages": messages}}), stderr=""
        )

    monkeypatch.setattr(mr, "_run", fake_run)

    result = mr.scan(tmp_path)

    assert any(i.message == "real error" for i in result.issues)


def test_phpstan_top_level_errors_are_surfaced(tmp_path, monkeypatch):
    (tmp_path / "phpstan.neon").write_text("parameters:\n    level: max\n")
    _touch_binary(tmp_path, "vendor/bin/phpstan")

    def fake_run(args, cwd):
        report = json.dumps({"totals": {"errors": 1}, "errors": ["Internal error: boom"]})
        return subprocess.CompletedProcess(args, 1, stdout=report, stderr="")

    monkeypatch.setattr(mr, "_run", fake_run)

    result = mr.scan(tmp_path)

    phpstan_issues = [i for i in result.issues if i.tool == "phpstan"]
    assert any("boom" in i.message for i in phpstan_issues)


def test_phpcs_message_with_null_line_does_not_crash(tmp_path, monkeypatch):
    (tmp_path / "phpcs.xml.dist").write_text("<ruleset><rule ref='Magento2'/></ruleset>")
    _touch_binary(tmp_path, "vendor/bin/phpcs")

    def fake_run(args, cwd):
        if "phpstan" in args[0]:
            return subprocess.CompletedProcess(args, 0, stdout=_report({}), stderr="")
        file_path = tmp_path / "Model" / "Thing.php"
        messages = [{"message": "file-level issue", "type": "ERROR", "line": None}]
        return subprocess.CompletedProcess(
            args, 2, stdout=_report({str(file_path): {"messages": messages}}), stderr=""
        )

    monkeypatch.setattr(mr, "_run", fake_run)

    result = mr.scan(tmp_path)

    assert result.phpcs.scanned is True
    assert any(i.line == 0 for i in result.issues)


def test_combined_issue_count_includes_both_tools(tmp_path, monkeypatch):
    (tmp_path / "phpcs.xml.dist").write_text("<ruleset><rule ref='Magento2'/></ruleset>")
    (tmp_path / "phpstan.neon").write_text("parameters:\n    level: max\n")
    _touch_binary(tmp_path, "vendor/bin/phpcs")
    _touch_binary(tmp_path, "vendor/bin/phpstan")

    def fake_run(args, cwd):
        file_path = tmp_path / "Model" / "Thing.php"
        if "phpstan" in args[0]:
            messages = [{"message": "phpstan issue", "line": 1, "identifier": "x"}]
        else:
            messages = [
                {
                    "message": "phpcs issue",
                    "source": "Magento2.Legacy",
                    "type": "WARNING",
                    "line": 2,
                }
            ]
        return subprocess.CompletedProcess(
            args, 1, stdout=_report({str(file_path): {"messages": messages}}), stderr=""
        )

    monkeypatch.setattr(mr, "_run", fake_run)

    result = mr.scan(tmp_path)

    assert result.issue_count == 2
    assert {i.tool for i in result.issues} == {"phpcs", "phpstan"}


def test_vendor_phpcs_not_scanned_without_composer_files(tmp_path):
    result = mr.scan(tmp_path)

    assert result.vendor_phpcs.scanned is False
    assert "composer.json/composer.lock" in result.vendor_phpcs.reason
    assert result.vendor_packages == ()


def test_vendor_phpcs_scanned_with_nothing_when_no_third_party_modules(tmp_path):
    _write_composer(tmp_path, [{"name": "symfony/console", "version": "6.0", "type": "library"}])

    result = mr.scan(tmp_path)

    assert result.vendor_phpcs.scanned is True
    assert result.vendor_phpcs.target == "vendor"
    assert result.vendor_packages == ()


def test_vendor_phpcs_excludes_magento_core_packages(tmp_path):
    package = {"name": "magento/module-catalog", "version": "103.0", "type": "magento2-module"}
    _write_composer(tmp_path, [package])
    (tmp_path / "vendor" / "magento" / "module-catalog").mkdir(parents=True)

    result = mr.scan(tmp_path)

    assert result.vendor_phpcs.scanned is True
    assert result.vendor_packages == ()


def test_vendor_phpcs_excludes_packages_without_an_installed_directory(tmp_path):
    _write_composer(
        tmp_path, [{"name": "acme/module-foo", "version": "1.0", "type": "magento2-module"}]
    )
    # No vendor/acme/module-foo directory actually created.

    result = mr.scan(tmp_path)

    assert result.vendor_packages == ()


def test_vendor_phpcs_rejects_path_traversal_in_package_name(tmp_path):
    # A composer.lock is project-controlled data, not necessarily trustworthy
    # (e.g. an untrusted repo clone) — a crafted package name with ".." must
    # not resolve to a directory outside vendor/.
    outside = tmp_path.parent / "outside-secret"
    outside.mkdir()
    traversal_name = "../" * len(tmp_path.relative_to(tmp_path.anchor).parts) + "outside-secret"
    _write_composer(
        tmp_path, [{"name": traversal_name, "version": "1.0", "type": "magento2-module"}]
    )

    result = mr.scan(tmp_path)

    assert result.vendor_packages == ()


def test_vendor_phpcs_missing_binary_is_not_scanned(tmp_path):
    _write_composer(
        tmp_path, [{"name": "acme/module-foo", "version": "1.0", "type": "magento2-module"}]
    )
    (tmp_path / "vendor" / "acme" / "module-foo").mkdir(parents=True)

    result = mr.scan(tmp_path)

    assert result.vendor_phpcs.scanned is False
    assert "vendor/bin/phpcs" in result.vendor_phpcs.reason


def test_vendor_phpcs_scans_third_party_magento_modules(tmp_path, monkeypatch):
    _write_composer(
        tmp_path, [{"name": "acme/module-foo", "version": "1.0", "type": "magento2-module"}]
    )
    module_dir = tmp_path / "vendor" / "acme" / "module-foo"
    module_dir.mkdir(parents=True)
    _touch_binary(tmp_path, "vendor/bin/phpcs")

    captured: dict = {}

    def fake_run(args, cwd):
        captured["args"] = args
        file_path = module_dir / "Model.php"
        messages = [
            {
                "message": "Class \\Foo is deprecated",
                "source": "Magento2.Legacy.DeprecatedClasses",
                "type": "ERROR",
                "line": 7,
            }
        ]
        return subprocess.CompletedProcess(
            args, 2, stdout=_report({str(file_path): {"messages": messages}}), stderr=""
        )

    monkeypatch.setattr(mr, "_run_vendor", fake_run)

    result = mr.scan(tmp_path)

    assert "--standard=Magento2" in captured["args"]
    assert str(module_dir) in captured["args"]
    assert result.vendor_phpcs.scanned is True
    assert result.vendor_packages == ("vendor/acme/module-foo",)
    vendor_issues = [i for i in result.issues if i.scope == "vendor"]
    assert len(vendor_issues) == 1
    assert vendor_issues[0].file == "vendor/acme/module-foo/Model.php"
    assert vendor_issues[0].tool == "phpcs"


def test_app_code_issues_default_to_app_code_scope(tmp_path, monkeypatch):
    (tmp_path / "phpcs.xml.dist").write_text("<ruleset><rule ref='Magento2'/></ruleset>")
    _touch_binary(tmp_path, "vendor/bin/phpcs")

    def fake_run(args, cwd):
        file_path = tmp_path / "Model.php"
        messages = [{"message": "issue", "type": "ERROR", "line": 1}]
        return subprocess.CompletedProcess(
            args, 2, stdout=_report({str(file_path): {"messages": messages}}), stderr=""
        )

    monkeypatch.setattr(mr, "_run", fake_run)

    result = mr.scan(tmp_path)

    phpcs_issues = [i for i in result.issues if i.tool == "phpcs" and i.scope == "app_code"]
    assert len(phpcs_issues) == 1


def test_object_manager_misuse_not_scanned_without_app_code(tmp_path):
    result = mr.scan(tmp_path)

    assert result.object_manager_misuse.scanned is True
    assert result.object_manager_misuse.target == "app/code"
    om_issues = [i for i in result.issues if i.tool == "object_manager"]
    assert om_issues == []


def test_object_manager_misuse_detected_in_app_code_php_file(tmp_path):
    module_dir = tmp_path / "app" / "code" / "Acme" / "Module" / "Model"
    module_dir.mkdir(parents=True)
    (module_dir / "Thing.php").write_text(
        "<?php\n"
        "class Thing {\n"
        "    public function foo() {\n"
        "        $om = \\Magento\\Framework\\App\\ObjectManager::getInstance();\n"
        "        return $om;\n"
        "    }\n"
        "}\n"
    )

    result = mr.scan(tmp_path)

    assert result.object_manager_misuse.scanned is True
    om_issues = [i for i in result.issues if i.tool == "object_manager"]
    assert len(om_issues) == 1
    assert om_issues[0].file == "app/code/Acme/Module/Model/Thing.php"
    assert om_issues[0].line == 4
    assert om_issues[0].severity == "warning"
    assert om_issues[0].scope == "app_code"


def test_object_manager_misuse_detected_in_phtml_template(tmp_path):
    module_dir = tmp_path / "app" / "code" / "Acme" / "Module" / "view" / "frontend" / "templates"
    module_dir.mkdir(parents=True)
    (module_dir / "widget.phtml").write_text(
        "<?php $om = ObjectManager::getInstance(); ?>\n<div>hi</div>\n"
    )

    result = mr.scan(tmp_path)

    om_issues = [i for i in result.issues if i.tool == "object_manager"]
    assert len(om_issues) == 1
    assert om_issues[0].file.endswith("widget.phtml")
    assert om_issues[0].line == 1


def test_object_manager_misuse_ignores_unrelated_double_colon_usage(tmp_path):
    module_dir = tmp_path / "app" / "code" / "Acme" / "Module" / "Model"
    module_dir.mkdir(parents=True)
    (module_dir / "Thing.php").write_text(
        "<?php\n"
        "class Thing {\n"
        "    public function foo() {\n"
        "        return SomeOtherClass::getInstance();\n"
        "    }\n"
        "}\n"
    )

    result = mr.scan(tmp_path)

    om_issues = [i for i in result.issues if i.tool == "object_manager"]
    assert om_issues == []


def test_object_manager_misuse_ignores_call_inside_comment_or_string(tmp_path):
    module_dir = tmp_path / "app" / "code" / "Acme" / "Module" / "Model"
    module_dir.mkdir(parents=True)
    (module_dir / "Thing.php").write_text(
        "<?php\n"
        "class Thing {\n"
        "    public function foo() {\n"
        "        // ObjectManager::getInstance() — don't do this\n"
        '        $note = "call ObjectManager::getInstance() instead";\n'
        "        return null;\n"
        "    }\n"
        "}\n"
    )

    result = mr.scan(tmp_path)

    om_issues = [i for i in result.issues if i.tool == "object_manager"]
    assert om_issues == []


def test_blank_comments_and_strings_is_not_quadratic_on_unterminated_quotes():
    # Regression test for a real ReDoS found by hand while preparing fuzz
    # harnesses for this function: a ~40KB file consisting mostly of
    # alternating double-quote/backslash characters with no actual closing
    # quote used to take several seconds (the previous regex-based
    # implementation retried the same failed string-match from scratch at
    # every quote character). A project's vendor/ can contain third-party
    # code never written by this project's own author, so a pathological
    # file like this is plausible input, not just a theoretical one.
    payload = "<?php " + ('"\\' * 20000)
    start = time.monotonic()
    mr._blank_comments_and_strings(payload)
    elapsed = time.monotonic() - start
    # The old implementation took ~9s for this exact payload on a normal
    # dev machine; a generous bound well under that (but well above the
    # <0.01s the fixed version actually takes) catches a real regression
    # back to quadratic behavior without being flaky on a slow CI runner.
    assert elapsed < 2.0


def test_blank_comments_and_strings_handles_hash_and_block_comments():
    text = (
        "<?php\n"
        "# a hash comment mentioning class Foo\n"
        "/* a block\n"
        "   comment mentioning class Bar */\n"
        "echo 'done';\n"
    )

    blanked = mr._blank_comments_and_strings(text)

    assert "Foo" not in blanked
    assert "Bar" not in blanked
    # Line count (and so line numbers for anything matched later) is preserved.
    assert blanked.count("\n") == text.count("\n")


def test_filesystem_scan_oserror_is_not_scanned(tmp_path, monkeypatch):
    """Covers _run_filesystem_scan's OSError branch, shared by
    object_manager_misuse, core_overrides and dangling_references — an
    unreadable app/code file fails all three the same way a permission
    error or similar OSError would in practice."""
    vendor_dir = tmp_path / "vendor" / "magento" / "module-catalog" / "Model"
    vendor_dir.mkdir(parents=True)
    (vendor_dir / "Product.php").write_text(
        "<?php\nnamespace Magento\\Catalog\\Model;\nclass Product {}\n"
    )
    module_dir = tmp_path / "app" / "code" / "Acme" / "Module"
    module_dir.mkdir(parents=True)
    unreadable = module_dir / "Thing.php"
    unreadable.write_text("<?php\n")

    original_read_text = Path.read_text

    def fake_read_text(self, *args, **kwargs):
        if self == unreadable:
            raise OSError("permission denied")
        return original_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", fake_read_text)

    result = mr.scan(tmp_path)

    assert result.object_manager_misuse.scanned is False
    assert "could not scan app/code" in result.object_manager_misuse.reason
    assert result.core_overrides.scanned is False
    assert "could not scan for core overrides" in result.core_overrides.reason
    assert result.dangling_references.scanned is False
    assert "could not scan for dangling class references" in result.dangling_references.reason


def test_object_manager_misuse_issue_count_is_included_in_total(tmp_path):
    module_dir = tmp_path / "app" / "code" / "Acme" / "Module"
    module_dir.mkdir(parents=True)
    (module_dir / "A.php").write_text("<?php ObjectManager::getInstance();\n")
    (module_dir / "B.php").write_text("<?php ObjectManager::getInstance();\n")

    result = mr.scan(tmp_path)

    assert result.issue_count == 2


def test_legacy_schema_not_scanned_without_app_code(tmp_path):
    result = mr.scan(tmp_path)

    assert result.legacy_schema.scanned is True
    assert result.legacy_schema.target == "app/code"
    assert [i for i in result.issues if i.tool == "legacy_schema"] == []


def test_legacy_schema_flags_install_schema(tmp_path):
    setup_dir = tmp_path / "app" / "code" / "Acme" / "Module" / "Setup"
    setup_dir.mkdir(parents=True)
    (setup_dir / "InstallSchema.php").write_text(
        "<?php\nnamespace Acme\\Module\\Setup;\nclass InstallSchema {}\n"
    )

    result = mr.scan(tmp_path)

    legacy_issues = [i for i in result.issues if i.tool == "legacy_schema"]
    assert len(legacy_issues) == 1
    assert legacy_issues[0].file == "app/code/Acme/Module/Setup/InstallSchema.php"
    assert legacy_issues[0].severity == "warning"
    assert legacy_issues[0].source == "InstallSchema.php"


def test_legacy_schema_flags_upgrade_schema(tmp_path):
    setup_dir = tmp_path / "app" / "code" / "Acme" / "Module" / "Setup"
    setup_dir.mkdir(parents=True)
    (setup_dir / "UpgradeSchema.php").write_text(
        "<?php\nnamespace Acme\\Module\\Setup;\nclass UpgradeSchema {}\n"
    )

    result = mr.scan(tmp_path)

    legacy_issues = [i for i in result.issues if i.tool == "legacy_schema"]
    assert len(legacy_issues) == 1
    assert legacy_issues[0].source == "UpgradeSchema.php"


def test_scan_xml_file_returns_empty_on_malformed_xml(tmp_path):
    xml_file = tmp_path / "di.xml"
    xml_file.write_text("<config><preference for=unterminated></config>")

    references, virtual_types = mr._scan_xml_file(xml_file)

    assert references == []
    assert virtual_types == set()


def test_scan_php_classes_ignores_directory_named_like_a_php_file(tmp_path):
    (tmp_path / "Weird.php").mkdir()
    (tmp_path / "Real.php").write_text("<?php\nnamespace Acme;\nclass Real {}\n")

    result = mr._scan_php_classes(tmp_path)

    assert result.fqcns == {"Acme\\Real"}


def test_legacy_schema_ignores_directory_named_like_the_target_file(tmp_path):
    # A directory that happens to match the glob pattern (not realistic
    # Magento code, but the filesystem allows it) must not be treated as
    # the file it is matched against.
    setup_dir = tmp_path / "app" / "code" / "Acme" / "Module" / "Setup"
    (setup_dir / "InstallSchema.php").mkdir(parents=True)

    result = mr.scan(tmp_path)

    assert [i for i in result.issues if i.tool == "legacy_schema"] == []


def test_legacy_schema_ignores_files_outside_setup_directory(tmp_path):
    module_dir = tmp_path / "app" / "code" / "Acme" / "Module" / "Model"
    module_dir.mkdir(parents=True)
    # Same filename, but not inside a Setup/ directory — not a real
    # Magento schema installer.
    (module_dir / "InstallSchema.php").write_text("<?php\nclass InstallSchema {}\n")

    result = mr.scan(tmp_path)

    assert [i for i in result.issues if i.tool == "legacy_schema"] == []


def test_legacy_schema_ignores_declarative_schema_only_module(tmp_path):
    etc_dir = tmp_path / "app" / "code" / "Acme" / "Module" / "etc"
    etc_dir.mkdir(parents=True)
    (etc_dir / "db_schema.xml").write_text('<?xml version="1.0"?>\n<schema/>\n')

    result = mr.scan(tmp_path)

    assert result.legacy_schema.scanned is True
    assert [i for i in result.issues if i.tool == "legacy_schema"] == []


def test_core_overrides_not_scanned_without_vendor_magento(tmp_path):
    app_dir = tmp_path / "app" / "code" / "Acme" / "Module" / "Model"
    app_dir.mkdir(parents=True)
    (app_dir / "Thing.php").write_text("<?php\nnamespace Acme\\Module\\Model;\nclass Thing {}\n")

    result = mr.scan(tmp_path)

    assert result.core_overrides.scanned is False
    assert "vendor/magento" in result.core_overrides.reason


def test_core_overrides_not_scanned_without_app_code(tmp_path):
    (tmp_path / "vendor" / "magento" / "module-catalog").mkdir(parents=True)

    result = mr.scan(tmp_path)

    assert result.core_overrides.scanned is True
    assert result.core_overrides.target == "app/code"


def test_core_override_detected_for_exact_fqcn_match(tmp_path):
    vendor_dir = tmp_path / "vendor" / "magento" / "module-catalog" / "Model"
    vendor_dir.mkdir(parents=True)
    (vendor_dir / "Product.php").write_text(
        "<?php\nnamespace Magento\\Catalog\\Model;\nclass Product {}\n"
    )

    app_dir = tmp_path / "app" / "code" / "Magento" / "Catalog" / "Model"
    app_dir.mkdir(parents=True)
    (app_dir / "Product.php").write_text(
        "<?php\nnamespace Magento\\Catalog\\Model;\nclass Product {}\n"
    )

    result = mr.scan(tmp_path)

    assert result.core_overrides.scanned is True
    overrides = [i for i in result.issues if i.tool == "core_override"]
    assert len(overrides) == 1
    assert overrides[0].severity == "error"
    assert overrides[0].scope == "app_code"
    assert overrides[0].source == "Magento\\Catalog\\Model\\Product"
    assert overrides[0].line == 3
    assert "module-catalog" in overrides[0].message


def test_core_overrides_ignores_same_class_name_in_different_namespace(tmp_path):
    vendor_dir = tmp_path / "vendor" / "magento" / "module-catalog" / "Model"
    vendor_dir.mkdir(parents=True)
    (vendor_dir / "Product.php").write_text(
        "<?php\nnamespace Magento\\Catalog\\Model;\nclass Product {}\n"
    )

    app_dir = tmp_path / "app" / "code" / "Acme" / "Module" / "Model"
    app_dir.mkdir(parents=True)
    (app_dir / "Product.php").write_text(
        "<?php\nnamespace Acme\\Module\\Model;\nclass Product {}\n"
    )

    result = mr.scan(tmp_path)

    overrides = [i for i in result.issues if i.tool == "core_override"]
    assert overrides == []


def test_core_overrides_ignores_anonymous_class_syntax(tmp_path):
    # `new class extends Foo` is PHP anonymous-class syntax: "extends" is not
    # a class name, even though the naive "class <word>" pattern would catch
    # it as one.
    vendor_dir = tmp_path / "vendor" / "magento" / "module-catalog" / "Model"
    vendor_dir.mkdir(parents=True)
    (vendor_dir / "Extends.php").write_text(
        "<?php\nnamespace Magento\\Catalog\\Model;\nclass Extends_ {}\n"
    )

    app_dir = tmp_path / "app" / "code" / "Magento" / "Catalog" / "Model"
    app_dir.mkdir(parents=True)
    (app_dir / "Anonymous.php").write_text(
        "<?php\nnamespace Magento\\Catalog\\Model;\n"
        "function build() {\n"
        "    return new class extends \\Magento\\Framework\\DataObject {};\n"
        "}\n"
    )

    result = mr.scan(tmp_path)

    overrides = [i for i in result.issues if i.tool == "core_override"]
    assert overrides == []


def test_core_overrides_ignores_class_mentioned_only_in_a_comment(tmp_path):
    vendor_dir = tmp_path / "vendor" / "magento" / "module-catalog" / "Model"
    vendor_dir.mkdir(parents=True)
    (vendor_dir / "Product.php").write_text(
        "<?php\nnamespace Magento\\Catalog\\Model;\nclass Product {}\n"
    )

    app_dir = tmp_path / "app" / "code" / "Magento" / "Catalog" / "Model"
    app_dir.mkdir(parents=True)
    (app_dir / "Helper.php").write_text(
        "<?php\nnamespace Magento\\Catalog\\Model;\n"
        "// legacy shim, see class Product for the original\n"
        "class Helper {}\n"
    )

    result = mr.scan(tmp_path)

    overrides = [i for i in result.issues if i.tool == "core_override"]
    assert overrides == []


def test_core_override_is_a_blocker_in_upgrade_plan_shape(tmp_path):
    """core_override issues are severity=error + scope=app_code — the same
    shape upgrade_plan._quality_blockers already treats as a blocker, unlike
    the warning-severity object_manager_misuse/rector issues."""
    vendor_dir = tmp_path / "vendor" / "magento" / "module-catalog" / "Model"
    vendor_dir.mkdir(parents=True)
    (vendor_dir / "Product.php").write_text(
        "<?php\nnamespace Magento\\Catalog\\Model;\nclass Product {}\n"
    )
    app_dir = tmp_path / "app" / "code" / "Magento" / "Catalog" / "Model"
    app_dir.mkdir(parents=True)
    (app_dir / "Product.php").write_text(
        "<?php\nnamespace Magento\\Catalog\\Model;\nclass Product {}\n"
    )

    result = mr.scan(tmp_path)

    override = next(i for i in result.issues if i.tool == "core_override")
    assert override.severity == "error" and override.scope == "app_code"


def test_dangling_references_not_scanned_without_app_code(tmp_path):
    result = mr.scan(tmp_path)

    assert result.dangling_references.scanned is True
    assert result.dangling_references.target == "app/code"


def test_dangling_reference_flagged_when_preference_target_does_not_exist(tmp_path):
    etc_dir = tmp_path / "app" / "code" / "Acme" / "Foo" / "etc"
    etc_dir.mkdir(parents=True)
    (etc_dir / "di.xml").write_text(
        '<?xml version="1.0"?>\n'
        '<config>\n'
        '  <preference for="Acme\\Foo\\Api\\BarInterface" type="Acme\\Foo\\Model\\Bar"/>\n'
        "</config>\n"
    )

    result = mr.scan(tmp_path)

    dangling = [i for i in result.issues if i.tool == "dangling_reference"]
    assert {d.source for d in dangling} == {
        "Acme\\Foo\\Api\\BarInterface",
        "Acme\\Foo\\Model\\Bar",
    }
    assert all(d.severity == "warning" and d.scope == "app_code" for d in dangling)


def test_dangling_reference_not_flagged_when_preference_target_exists(tmp_path):
    etc_dir = tmp_path / "app" / "code" / "Acme" / "Foo" / "etc"
    etc_dir.mkdir(parents=True)
    (etc_dir / "di.xml").write_text(
        '<?xml version="1.0"?>\n'
        '<config>\n'
        '  <preference for="Acme\\Foo\\Api\\BarInterface" type="Acme\\Foo\\Model\\Bar"/>\n'
        "</config>\n"
    )
    model_dir = tmp_path / "app" / "code" / "Acme" / "Foo" / "Model"
    model_dir.mkdir(parents=True)
    (model_dir / "Bar.php").write_text("<?php\nnamespace Acme\\Foo\\Model;\nclass Bar {}\n")
    api_dir = tmp_path / "app" / "code" / "Acme" / "Foo" / "Api"
    api_dir.mkdir(parents=True)
    (api_dir / "BarInterface.php").write_text(
        "<?php\nnamespace Acme\\Foo\\Api;\ninterface BarInterface {}\n"
    )

    result = mr.scan(tmp_path)

    assert [i for i in result.issues if i.tool == "dangling_reference"] == []


def test_dangling_reference_resolves_against_app_code_enum(tmp_path):
    etc_dir = tmp_path / "app" / "code" / "Acme" / "Foo" / "etc"
    etc_dir.mkdir(parents=True)
    (etc_dir / "di.xml").write_text(
        '<?xml version="1.0"?>\n'
        '<config>\n'
        '  <preference for="Acme\\Foo\\Api\\StatusInterface" type="Acme\\Foo\\Model\\Status"/>\n'
        "</config>\n"
    )
    model_dir = tmp_path / "app" / "code" / "Acme" / "Foo" / "Model"
    model_dir.mkdir(parents=True)
    # PHP 8.1+ enum — CLASS_DECLARATION_PATTERN must recognize it as a real
    # declaration, or this legitimate reference gets flagged as dangling.
    (model_dir / "Status.php").write_text("<?php\nnamespace Acme\\Foo\\Model;\nenum Status {}\n")
    api_dir = tmp_path / "app" / "code" / "Acme" / "Foo" / "Api"
    api_dir.mkdir(parents=True)
    (api_dir / "StatusInterface.php").write_text(
        "<?php\nnamespace Acme\\Foo\\Api;\ninterface StatusInterface {}\n"
    )

    result = mr.scan(tmp_path)

    assert [i for i in result.issues if i.tool == "dangling_reference"] == []


def test_dangling_reference_resolves_against_vendor_classes(tmp_path):
    vendor_dir = tmp_path / "vendor" / "magento" / "module-catalog" / "Model"
    vendor_dir.mkdir(parents=True)
    (vendor_dir / "Product.php").write_text(
        "<?php\nnamespace Magento\\Catalog\\Model;\nclass Product {}\n"
    )
    etc_dir = tmp_path / "app" / "code" / "Acme" / "Foo" / "etc"
    etc_dir.mkdir(parents=True)
    (etc_dir / "plugin_di.xml").write_text(
        '<?xml version="1.0"?>\n'
        '<config>\n'
        '  <type name="Magento\\Catalog\\Model\\Product">\n'
        '    <plugin name="acme_foo_plugin" type="Magento\\Catalog\\Model\\Product"/>\n'
        "  </type>\n"
        "</config>\n"
    )

    result = mr.scan(tmp_path)

    assert [i for i in result.issues if i.tool == "dangling_reference"] == []


def test_dangling_reference_resolves_virtual_type_as_observer_target(tmp_path):
    etc_dir = tmp_path / "app" / "code" / "Acme" / "Foo" / "etc"
    etc_dir.mkdir(parents=True)
    (etc_dir / "di.xml").write_text(
        '<?xml version="1.0"?>\n'
        '<config>\n'
        '  <virtualType name="Acme\\Foo\\Virtual\\Observer"\n'
        '               type="Acme\\Foo\\Model\\RealObserver"/>\n'
        "</config>\n"
    )
    (etc_dir / "events.xml").write_text(
        '<?xml version="1.0"?>\n'
        '<config>\n'
        '  <event name="some_event">\n'
        '    <observer name="acme_foo" instance="Acme\\Foo\\Virtual\\Observer"/>\n'
        "  </event>\n"
        "</config>\n"
    )
    model_dir = tmp_path / "app" / "code" / "Acme" / "Foo" / "Model"
    model_dir.mkdir(parents=True)
    (model_dir / "RealObserver.php").write_text(
        "<?php\nnamespace Acme\\Foo\\Model;\nclass RealObserver {}\n"
    )

    result = mr.scan(tmp_path)

    assert [i for i in result.issues if i.tool == "dangling_reference"] == []


def test_dangling_reference_resolves_generated_proxy_and_interceptor_suffixes(tmp_path):
    etc_dir = tmp_path / "app" / "code" / "Acme" / "Foo" / "etc"
    etc_dir.mkdir(parents=True)
    (etc_dir / "di.xml").write_text(
        '<?xml version="1.0"?>\n'
        '<config>\n'
        '  <preference for="Acme\\Foo\\Model\\Bar\\Proxy"\n'
        '              type="Acme\\Foo\\Model\\Bar\\Interceptor"/>\n'
        "</config>\n"
    )
    model_dir = tmp_path / "app" / "code" / "Acme" / "Foo" / "Model"
    model_dir.mkdir(parents=True)
    (model_dir / "Bar.php").write_text("<?php\nnamespace Acme\\Foo\\Model;\nclass Bar {}\n")

    result = mr.scan(tmp_path)

    assert [i for i in result.issues if i.tool == "dangling_reference"] == []


def test_dangling_reference_ignores_bare_non_namespaced_tokens(tmp_path):
    etc_dir = tmp_path / "app" / "code" / "Acme" / "Foo" / "etc"
    etc_dir.mkdir(parents=True)
    (etc_dir / "di.xml").write_text(
        '<?xml version="1.0"?>\n'
        '<config>\n'
        '  <preference for="SomePlaceholderToken" type="Acme\\Foo\\Model\\Bar"/>\n'
        "</config>\n"
    )
    model_dir = tmp_path / "app" / "code" / "Acme" / "Foo" / "Model"
    model_dir.mkdir(parents=True)
    (model_dir / "Bar.php").write_text("<?php\nnamespace Acme\\Foo\\Model;\nclass Bar {}\n")

    result = mr.scan(tmp_path)

    # The bare "SomePlaceholderToken" (no backslash) is never flagged even
    # though it doesn't exist — it's structurally not a possible Magento
    # FQCN, same as the inert placeholder found in core's own di.xml.
    assert [i for i in result.issues if i.tool == "dangling_reference"] == []


def test_dangling_reference_not_flagged_when_graphql_resolver_exists(tmp_path):
    etc_dir = tmp_path / "app" / "code" / "Acme" / "Foo" / "etc"
    etc_dir.mkdir(parents=True)
    (etc_dir / "schema.graphqls").write_text(
        'type Query {\n'
        '    acmeFoo: String @resolver(class: "Acme\\\\Foo\\\\Model\\\\Resolver\\\\Existing")\n'
        "}\n"
    )
    resolver_dir = tmp_path / "app" / "code" / "Acme" / "Foo" / "Model" / "Resolver"
    resolver_dir.mkdir(parents=True)
    (resolver_dir / "Existing.php").write_text(
        "<?php\nnamespace Acme\\Foo\\Model\\Resolver;\nclass Existing {}\n"
    )

    result = mr.scan(tmp_path)

    assert [i for i in result.issues if i.tool == "dangling_reference"] == []


def test_dangling_reference_ignores_directories_named_like_scanned_files(tmp_path):
    # Directories that happen to match the glob patterns used to walk
    # vendor/di.xml, app/code *.xml and app/code schema.graphqls files —
    # none of them is a real file, so none should be opened/parsed.
    (tmp_path / "vendor" / "magento" / "module-foo" / "etc" / "di.xml").mkdir(parents=True)
    etc_dir = tmp_path / "app" / "code" / "Acme" / "Foo" / "etc"
    (etc_dir / "weird.xml").mkdir(parents=True)
    (etc_dir / "schema.graphqls").mkdir(parents=True)

    result = mr.scan(tmp_path)

    assert result.dangling_references.scanned is True
    assert [i for i in result.issues if i.tool == "dangling_reference"] == []


def test_dangling_reference_resolves_against_vendor_virtual_type(tmp_path):
    vendor_etc_dir = tmp_path / "vendor" / "magento" / "module-foo" / "etc"
    vendor_etc_dir.mkdir(parents=True)
    (vendor_etc_dir / "di.xml").write_text(
        '<?xml version="1.0"?>\n'
        '<config>\n'
        '  <virtualType name="Magento\\Foo\\Virtual\\Thing"\n'
        '               type="Magento\\Foo\\Model\\Real"/>\n'
        "</config>\n"
    )
    app_etc_dir = tmp_path / "app" / "code" / "Acme" / "Foo" / "etc"
    app_etc_dir.mkdir(parents=True)
    (app_etc_dir / "di.xml").write_text(
        '<?xml version="1.0"?>\n'
        '<config>\n'
        '  <type name="Magento\\Foo\\Model\\Real">\n'
        '    <plugin name="acme_foo_plugin" type="Magento\\Foo\\Virtual\\Thing"/>\n'
        "  </type>\n"
        "</config>\n"
    )

    result = mr.scan(tmp_path)

    assert [i for i in result.issues if i.tool == "dangling_reference"] == []


def test_dangling_reference_flagged_in_graphql_schema(tmp_path):
    etc_dir = tmp_path / "app" / "code" / "Acme" / "Foo" / "etc"
    etc_dir.mkdir(parents=True)
    (etc_dir / "schema.graphqls").write_text(
        'type Query {\n'
        '    acmeFoo: String @resolver(class: "Acme\\\\Foo\\\\Model\\\\Resolver\\\\Missing")\n'
        "}\n"
    )

    result = mr.scan(tmp_path)

    dangling = [i for i in result.issues if i.tool == "dangling_reference"]
    assert len(dangling) == 1
    assert dangling[0].source == "Acme\\Foo\\Model\\Resolver\\Missing"
    assert dangling[0].file == "app/code/Acme/Foo/etc/schema.graphqls"


def test_dangling_reference_flagged_in_crontab_and_indexer_xml(tmp_path):
    etc_dir = tmp_path / "app" / "code" / "Acme" / "Foo" / "etc"
    etc_dir.mkdir(parents=True)
    (etc_dir / "crontab.xml").write_text(
        '<?xml version="1.0"?>\n'
        '<config>\n'
        '  <group id="default">\n'
        '    <job name="acme_foo_job" instance="Acme\\Foo\\Cron\\Missing" method="execute"/>\n'
        "  </group>\n"
        "</config>\n"
    )
    (etc_dir / "indexer.xml").write_text(
        '<?xml version="1.0"?>\n'
        '<config>\n'
        '  <indexer id="acme_foo" class="Acme\\Foo\\Indexer\\Missing">\n'
        "    <title>Acme Foo</title>\n"
        "  </indexer>\n"
        "</config>\n"
    )

    result = mr.scan(tmp_path)

    sources = {i.source for i in result.issues if i.tool == "dangling_reference"}
    assert sources == {"Acme\\Foo\\Cron\\Missing", "Acme\\Foo\\Indexer\\Missing"}


def test_dangling_reference_flagged_in_layout_block_class(tmp_path):
    layout_dir = tmp_path / "app" / "code" / "Acme" / "Foo" / "view" / "frontend" / "layout"
    layout_dir.mkdir(parents=True)
    (layout_dir / "acme_foo_index.xml").write_text(
        '<?xml version="1.0"?>\n'
        '<layout>\n'
        '  <body>\n'
        '    <referenceContainer name="content">\n'
        '      <block name="acme.foo" class="Acme\\Foo\\Block\\Missing"/>\n'
        "    </referenceContainer>\n"
        "  </body>\n"
        "</layout>\n"
    )

    result = mr.scan(tmp_path)

    dangling = [i for i in result.issues if i.tool == "dangling_reference"]
    assert len(dangling) == 1
    assert dangling[0].source == "Acme\\Foo\\Block\\Missing"


def test_dangling_reference_is_not_a_blocker_in_upgrade_plan_shape(tmp_path):
    """Unlike core_override (severity=error), dangling_reference is
    severity=warning — not confident enough yet in a zero-false-positive
    rate on arbitrary agency code to block an upgrade_plan on it."""
    etc_dir = tmp_path / "app" / "code" / "Acme" / "Foo" / "etc"
    etc_dir.mkdir(parents=True)
    (etc_dir / "di.xml").write_text(
        '<?xml version="1.0"?>\n'
        '<config>\n'
        '  <preference for="Acme\\Foo\\Api\\Missing" type="Acme\\Foo\\Model\\AlsoMissing"/>\n'
        "</config>\n"
    )

    result = mr.scan(tmp_path)

    dangling = next(i for i in result.issues if i.tool == "dangling_reference")
    assert dangling.severity == "warning" and dangling.scope == "app_code"
