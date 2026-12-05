# ClusterFuzzLite builder for the Python fuzz harnesses in this directory.
# Only module_risk.py's/composer_semver.py's own pure-Python parsers
# (regex, stdlib ElementTree) are exercised — no PHP, Composer or any
# subprocess tooling is needed to build or run them.
FROM gcr.io/oss-fuzz-base/base-builder-python@sha256:0a99205a0f4be030a6fe64ac4f698156cd34a61f763acb195f9f410dfe254cff

COPY . $SRC/mcp-magento-audit
COPY .clusterfuzzlite/build.sh $SRC/build.sh
WORKDIR $SRC/mcp-magento-audit
