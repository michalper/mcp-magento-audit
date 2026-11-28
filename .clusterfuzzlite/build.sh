#!/bin/bash -eu

# base-builder-python doesn't ship atheris itself -- every OSS-Fuzz Python
# project installs it explicitly in build.sh. Pinned by hash (Scorecard's
# Pinned-Dependencies check) to 3.0.0, the newest release that still ships
# a cp311 wheel -- needed because this image's own Python is 3.11 (see the
# comment below). Hashes cover the cp311/cp312/cp313 wheels and the sdist
# so this survives a future base image bump to a newer Python without
# needing to float the atheris version too. pip's --hash only works inside
# a requirements file (-r), not as a bare install-command flag, hence the
# heredoc.
cat <<'EOF' > /tmp/atheris-requirements.txt
atheris==3.0.0 \
  --hash=sha256:8a5c8a781467c187da40fd29139784193e2647058831f837f675d0bb8cbd8746 \
  --hash=sha256:510e502c57b6dc615fb174066407af620d4c7f73cf08a782c86e7761bf12c4eb \
  --hash=sha256:a402cdca8a650d1371050b1f9552eb4cdc488d2db64950d603c4560318365eac \
  --hash=sha256:1f0929c7bc3040f3fe4102e557718734190cf2d7718bbb8e3ce6d3eb56ef5bb3
EOF
pip3 install --require-hashes -r /tmp/atheris-requirements.txt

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
