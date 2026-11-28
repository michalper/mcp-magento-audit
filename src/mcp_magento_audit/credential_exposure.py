"""Checks for credentials accidentally committed to git.

Two checks, both scoped to files `git ls-files` says are *already tracked*
— reporting what's actually been committed, not what `.gitignore` currently
excludes (a file can be gitignored today and still sit in history from
before that rule existed, or before it was added at all):

1. `app/etc/env.php` tracked by git at all — it holds the database
   password and crypt key, and committing it once during initial setup
   (then never removing it, even after fixing `.gitignore` going forward)
   is a common, concrete agency mistake.
2. A narrow, high-confidence regex scan over every other git-tracked file
   under `app/code` for exactly two patterns that are essentially never a
   false positive: an AWS access key ID and a PEM private key header.
   Deliberately not a generic entropy/secret scanner — that would trade
   away the near-zero false-positive bar every other check here holds
   itself to (see ROADMAP.md) for broader coverage this project isn't
   confident it can deliver without many more real-world samples to
   verify against.

Shells out to `git ls-files` directly (not through `_process.run`, unlike
every other subprocess-based check here) — this inspects the git
repository itself, a host-filesystem concept independent of whichever
PHP/Composer environment `MCP_MAGENTO_AUDIT_EXEC_PREFIX` might point
subprocess calls at, and wrapping it in a prefix meant for a project's own
PHP tooling container risks breaking on a container that simply doesn't
have git installed.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

GIT_TIMEOUT_SECONDS = 30
MAX_STORED_FINDINGS = 50
SENSITIVE_TRACKED_FILES = ("app/etc/env.php",)
AWS_ACCESS_KEY_PATTERN = re.compile(r"\bAKIA[0-9A-Z]{16}\b")
PEM_PRIVATE_KEY_PATTERN = re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----")


@dataclass(frozen=True)
class CredentialExposure:
    kind: str  # "tracked_env_php" | "aws_access_key" | "pem_private_key"
    file: str
    line: int
    message: str


@dataclass(frozen=True)
class CredentialExposureResult:
    scanned: bool
    reason: str | None
    finding_count: int
    findings: tuple[CredentialExposure, ...]


def _run_git(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # nosec B603 B607 - fixed argv, no shell, 'git' trusted off PATH same as every other dev tool this project shells out to
        ["git", *args], cwd=cwd, capture_output=True, text=True, timeout=GIT_TIMEOUT_SECONDS
    )


def _tracked_files(project_path: Path) -> list[str] | None:
    try:
        result = _run_git(["ls-files"], project_path)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    return [line for line in result.stdout.splitlines() if line]


def _empty(reason: str) -> CredentialExposureResult:
    return CredentialExposureResult(scanned=False, reason=reason, finding_count=0, findings=())


def check(project_path: Path) -> CredentialExposureResult:
    if not (project_path / ".git").exists():
        return _empty("not a git repository (no .git directory) — nothing to check")

    tracked = _tracked_files(project_path)
    if tracked is None:
        reason = "could not run `git ls-files` — is git installed and is this a git repository?"
        return _empty(reason)

    tracked_set = set(tracked)
    findings: list[CredentialExposure] = [
        CredentialExposure(
            kind="tracked_env_php",
            file=sensitive,
            line=0,
            message=(
                f"{sensitive} is tracked by git — it holds the database password and "
                "crypt key. Remove it from version control (git rm --cached) and "
                "rotate the crypt key; it's unsafe even after removal if it was ever "
                "pushed, since it stays in history."
            ),
        )
        for sensitive in SENSITIVE_TRACKED_FILES
        if sensitive in tracked_set
    ]

    patterns = (
        (AWS_ACCESS_KEY_PATTERN, "aws_access_key", "an AWS access key ID"),
        (PEM_PRIVATE_KEY_PATTERN, "pem_private_key", "a PEM private key header"),
    )
    for relative in tracked:
        if not relative.startswith("app/code/"):
            continue
        try:
            text = (project_path / relative).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for pattern, kind, label in patterns:
            for match in pattern.finditer(text):
                line = text.count("\n", 0, match.start()) + 1
                findings.append(
                    CredentialExposure(
                        kind=kind,
                        file=relative,
                        line=line,
                        message=(
                            f"{label} appears to be committed here — rotate it and remove it "
                            "from git history, not just this file."
                        ),
                    )
                )

    # `finding_count` is the true total; `findings` itself is capped so a
    # badly-exposed project can't blow up the result size.
    return CredentialExposureResult(
        scanned=True,
        reason=None,
        finding_count=len(findings),
        findings=tuple(findings[:MAX_STORED_FINDINGS]),
    )
