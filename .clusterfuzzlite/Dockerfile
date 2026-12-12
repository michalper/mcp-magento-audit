# ClusterFuzzLite builder for the Python fuzz harnesses in this directory.
# Only module_risk.py's/composer_semver.py's own pure-Python parsers
# (regex, stdlib ElementTree) are exercised — no PHP, Composer or any
# subprocess tooling is needed to build or run them.
FROM gcr.io/oss-fuzz-base/base-builder-python@sha256:082662bb4b0e1e1335bf1856ee2cfeee2198b1bf6f9314b534495f535f354726

COPY . $SRC/mcp-magento-audit
COPY .clusterfuzzlite/build.sh $SRC/build.sh
WORKDIR $SRC/mcp-magento-audit
