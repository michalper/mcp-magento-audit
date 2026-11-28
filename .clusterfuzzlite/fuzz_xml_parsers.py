"""ClusterFuzzLite harness for module_risk.py's declarative-XML parser
(_scan_xml_file, covering di.xml/events.xml/crontab.xml/layout XML/
indexer.xml): these read a scanned project's own vendor/app-code XML
files, which for a third-party extension is attacker-controlled input, not
a test fixture. Its own contract (an ET.ParseError on malformed XML is
caught internally and returns ([], set())) means any OTHER exception here
is a real bug, not expected behavior.
"""

import sys
import tempfile
from pathlib import Path

import atheris

with atheris.instrument_imports():
    from mcp_magento_audit.module_risk import _scan_xml_file


def TestOneInput(data: bytes) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "fuzz.xml"
        path.write_bytes(data)
        _scan_xml_file(path)


atheris.Setup(sys.argv, TestOneInput)
atheris.Fuzz()
