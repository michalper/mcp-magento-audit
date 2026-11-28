"""ClusterFuzzLite harness for module_risk.py's PHP class-declaration
parser (_declared_classes, and the _blank_comments_and_strings tokenizer it
calls first): scan_module_risk reads every .php file under a project's
vendor/ and app/code, including third-party extensions never written by
this project's own author -- a malformed or adversarial .php file reaching
this parser is attacker-controlled input, not a test fixture.

_declared_classes has no documented exception contract beyond normal
read_text decoding -- it's expected to handle arbitrary byte input without
raising, and (just as important for an untrusted-input parser) without an
unbounded slowdown either. _blank_comments_and_strings used to be a regex
with exactly that second problem -- a real ReDoS, found by hand before this
harness existed (see its own docstring) -- so this harness also exists to
catch a regression back to that shape, not just a crash.
"""

import sys
import tempfile
from pathlib import Path

import atheris

with atheris.instrument_imports():
    from mcp_magento_audit.module_risk import _declared_classes


def TestOneInput(data: bytes) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "Fuzz.php"
        path.write_bytes(data)
        _declared_classes(path)


atheris.Setup(sys.argv, TestOneInput)
atheris.Fuzz()
