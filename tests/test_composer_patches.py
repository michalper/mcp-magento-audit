import json

from mcp_magento_audit import composer_patches as cp


def _write_composer_json(tmp_path, data: dict) -> None:
    (tmp_path / "composer.json").write_text(json.dumps(data))


def test_no_composer_json_is_not_scanned(tmp_path):
    result = cp.check(tmp_path)

    assert result.scanned is False
    assert "composer.json" in result.reason
    assert result.patch_count == 0


def test_invalid_composer_json_is_not_scanned(tmp_path):
    (tmp_path / "composer.json").write_text("not json")

    result = cp.check(tmp_path)

    assert result.scanned is False
    assert "not valid JSON" in result.reason


def test_no_extra_patches_reports_zero(tmp_path):
    _write_composer_json(tmp_path, {"require": {}})

    result = cp.check(tmp_path)

    assert result.scanned is True
    assert result.patch_count == 0
    assert result.patches == ()


def test_patches_declared_inline_in_composer_json(tmp_path):
    _write_composer_json(
        tmp_path,
        {
            "extra": {
                "patches": {
                    "magento/module-catalog": {
                        "Fix some bug": "patches/catalog-fix.patch",
                    }
                }
            }
        },
    )

    result = cp.check(tmp_path)

    assert result.scanned is True
    assert result.patch_count == 1
    patch = result.patches[0]
    assert patch.package == "magento/module-catalog"
    assert patch.description == "Fix some bug"
    assert patch.source == "patches/catalog-fix.patch"


def test_patches_file_is_merged_in(tmp_path):
    _write_composer_json(
        tmp_path,
        {
            "extra": {
                "patches-file": "composer.patches.json",
                "patches": {
                    "magento/module-catalog": {"Inline fix": "patches/a.patch"},
                },
            }
        },
    )
    (tmp_path / "composer.patches.json").write_text(
        json.dumps(
            {
                "patches": {
                    "magento/module-checkout": {"Checkout fix": "patches/b.patch"},
                }
            }
        )
    )

    result = cp.check(tmp_path)

    assert result.scanned is True
    assert result.patch_count == 2
    by_package = {p.package: p for p in result.patches}
    assert by_package["magento/module-catalog"].source == "patches/a.patch"
    assert by_package["magento/module-checkout"].source == "patches/b.patch"


def test_missing_patches_file_is_not_scanned(tmp_path):
    _write_composer_json(tmp_path, {"extra": {"patches-file": "composer.patches.json"}})

    result = cp.check(tmp_path)

    assert result.scanned is False
    assert "composer.patches.json" in result.reason


def test_patches_beyond_cap_are_truncated_but_count_is_true_total(tmp_path):
    patches = {
        f"vendor/module{i}": {"fix": f"patches/{i}.patch"} for i in range(cp.MAX_STORED_PATCHES + 5)
    }
    _write_composer_json(tmp_path, {"extra": {"patches": patches}})

    result = cp.check(tmp_path)

    assert result.patch_count == cp.MAX_STORED_PATCHES + 5
    assert len(result.patches) == cp.MAX_STORED_PATCHES
