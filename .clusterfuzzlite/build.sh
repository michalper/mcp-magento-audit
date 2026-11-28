#!/bin/bash -eu

# base-builder-python doesn't ship atheris itself -- every OSS-Fuzz Python
# project installs it explicitly in build.sh.
pip3 install atheris

# Installs mcp_magento_audit as a real importable package (pyproject.toml
# already declares it under src/), so the fuzz harnesses below can
# `import mcp_magento_audit.*` without any PYTHONPATH wiring.
cd "$SRC/mcp-magento-audit"
pip3 install .

for fuzzer in .clusterfuzzlite/fuzz_*.py; do
  compile_python_fuzzer "$fuzzer"
done
