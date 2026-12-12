# Runs the MCP server itself (stdio transport) — this image does not bundle
# PHP/Composer, so the subprocess-based checks (module_risk's phpcs/phpstan/
# rector, security_audit, outdated_packages) report scanned=false with a
# reason when run from inside this container. See README.md's
# "Projects that develop inside Docker/DDEV/Warden/Lando" section for
# MCP_MAGENTO_AUDIT_EXEC_PREFIX, which exists for exactly this situation.
FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

WORKDIR /app
COPY . .
# Scorecard's Pinned-Dependencies check flags this as an unpinned pip
# install, but it's installing the local source tree (this repo's own
# code, already fixed by the checked-out commit), not a floating external
# package -- there's no upstream version or hash to pin here.
RUN pip install --no-cache-dir .

ENTRYPOINT ["mcp-magento-audit"]
