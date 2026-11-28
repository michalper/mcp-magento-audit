"""ClusterFuzzLite harness for composer_semver.satisfies: `constraint` comes
from an installed package's own composer.json `require` field, which for a
third-party vendor package is attacker-controlled input, not something this
project's own code produced. satisfies has a documented contract — raise
ConstraintError on anything unparsable — so that's the one exception this
harness lets through; anything else (a crash, a hang, a wrong-but-silent
answer feeding into check_updates' "blocks"/"ok" verdict) is a real bug.
"""

import contextlib
import sys

import atheris

with atheris.instrument_imports():
    from mcp_magento_audit.composer_semver import ConstraintError, satisfies


def TestOneInput(data: bytes) -> None:
    fdp = atheris.FuzzedDataProvider(data)
    constraint = fdp.ConsumeUnicodeNoSurrogates(fdp.remaining_bytes() // 2)
    version = fdp.ConsumeUnicodeNoSurrogates(fdp.remaining_bytes())
    with contextlib.suppress(ConstraintError):
        satisfies(constraint, version)


atheris.Setup(sys.argv, TestOneInput)
atheris.Fuzz()
