# ClusterFuzzLite builder for the Python fuzz harnesses in this directory.
# Only module_risk.py's/composer_semver.py's own pure-Python parsers
# (regex, stdlib ElementTree) are exercised — no PHP, Composer or any
# subprocess tooling is needed to build or run them.
FROM gcr.io/oss-fuzz-base/base-builder-python@sha256:ed78b82bdc5a9fde750bc83f50594042a8918f2ddb5a2f6e7b1a4b8ad79c893c

COPY . $SRC/mcp-magento-audit
COPY .clusterfuzzlite/build.sh $SRC/build.sh
WORKDIR $SRC/mcp-magento-audit
