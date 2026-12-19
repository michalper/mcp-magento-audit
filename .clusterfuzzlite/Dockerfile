# ClusterFuzzLite builder for the Python fuzz harnesses in this directory.
# Only module_risk.py's/composer_semver.py's own pure-Python parsers
# (regex, stdlib ElementTree) are exercised — no PHP, Composer or any
# subprocess tooling is needed to build or run them.
FROM gcr.io/oss-fuzz-base/base-builder-python@sha256:30ece0bc85d3fb059d89931e509c5e3b367434de2fa69a23d83eed61e44fe6f6

COPY . $SRC/mcp-magento-audit
COPY .clusterfuzzlite/build.sh $SRC/build.sh
WORKDIR $SRC/mcp-magento-audit
