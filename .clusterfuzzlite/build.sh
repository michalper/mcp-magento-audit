#!/bin/bash -eu

# base-builder-python doesn't ship atheris itself -- every OSS-Fuzz Python
# project installs it explicitly in build.sh.
pip3 install atheris

# Installs mcp_magento_audit as a real importable package (pyproject.toml
# already declares it under src/), so the fuzz harnesses below can
# `import mcp_magento_audit.*` without any PYTHONPATH wiring.
#
# --ignore-requires-python: this image's own Python (3.11 as of this
# writing) is older than this package's requires-python (">=3.12" in
# pyproject.toml), which pip would otherwise refuse to install for. The
# actual modules the fuzz harnesses import (module_risk.py,
# composer_semver.py, and _process.py underneath them) are deliberately
# kept free of any syntax newer than 3.11 supports (see _process.py's own
# comment on this) specifically so this flag is safe to pass -- it's
# overriding a metadata check, not working around a real syntax
# incompatibility. This never affects a real install from PyPI, which
# still correctly requires and gets Python 3.12+.
cd "$SRC/mcp-magento-audit"
pip3 install --ignore-requires-python .

for fuzzer in .clusterfuzzlite/fuzz_*.py; do
  compile_python_fuzzer "$fuzzer"
done
