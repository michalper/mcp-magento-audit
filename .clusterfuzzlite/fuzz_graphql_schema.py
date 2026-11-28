"""ClusterFuzzLite harness for module_risk.py's schema.graphqls parser
(_graphql_class_references) -- a scanned project's own file, so untrusted
input for the same reason as the XML/PHP harnesses in this directory. Pure
regex over decoded text, no documented exception contract beyond normal
read_text decoding.
"""

import sys
import tempfile
from pathlib import Path

import atheris

with atheris.instrument_imports():
    from mcp_magento_audit.module_risk import _graphql_class_references


def TestOneInput(data: bytes) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "schema.graphqls"
        path.write_bytes(data)
        _graphql_class_references(path)


atheris.Setup(sys.argv, TestOneInput)
atheris.Fuzz()
