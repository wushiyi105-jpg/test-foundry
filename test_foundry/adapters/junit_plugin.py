"""Bounded JUnit XML sink used only inside the pytest subprocess.

pytest's own ``--junitxml`` writer opens the destination and writes without a
size limit.  This plugin instead collects reports and writes at most the byte
budget supplied by the runner, marking a sidecar file when the report had to be
truncated.  The runner still treats the report as untrusted input.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from xml.etree import ElementTree as ET

_RECORDS: dict[str, dict[str, str]] = {}
_ORDER: list[str] = []
_COLLECTION_ERRORS: list[dict[str, str]] = []
_MESSAGE_LIMIT = 12000
_IDENTIFIER = re.compile(r"^([A-Za-z_][\w.]*):")


def pytest_runtest_logreport(report: object) -> None:
    nodeid = str(getattr(report, "nodeid", "") or "unknown")
    when = str(getattr(report, "when", "") or "")
    status = ""
    if bool(getattr(report, "failed", False)):
        status = "failed" if when == "call" else "error"
    elif bool(getattr(report, "skipped", False)):
        status = "skipped"
    elif when == "call" and bool(getattr(report, "passed", False)):
        status = "passed"
    if not status:
        return
    message, text = _message(report)
    row = _RECORDS.get(nodeid)
    if row is None:
        row = {"status": status, "message": message, "text": text}
        _RECORDS[nodeid] = row
        _ORDER.append(nodeid)
        return
    if status == "error" or (status == "failed" and row["status"] == "passed"):
        row["status"] = status
        row["message"] = message
        row["text"] = text
    elif row["status"] == "passed" and status == "skipped":
        row["status"] = "skipped"
        row["message"] = message
        row["text"] = text


def pytest_collectreport(report: object) -> None:
    if not bool(getattr(report, "failed", False)):
        return
    message, text = _message(report)
    _COLLECTION_ERRORS.append(
        {
            "nodeid": str(getattr(report, "nodeid", "") or "collection"),
            "message": message,
            "text": text,
        }
    )


def pytest_sessionfinish(session: object, exitstatus: int) -> None:
    del session, exitstatus
    raw_path = os.environ.get("TF_JUNIT_PATH", "").strip()
    if not raw_path:
        return
    path = Path(raw_path)
    marker = Path(raw_path + ".truncated")
    limit = max(1024, int(os.environ.get("TF_JUNIT_LIMIT", "200000")))
    root = ET.Element("testsuites")
    suite = ET.SubElement(root, "testsuite", name="pytest")
    added = 0
    failures = errors = skipped = 0
    truncated = False
    for item in _COLLECTION_ERRORS:
        case = _testcase(
            "pytest.collection", item["nodeid"], "error", item["message"], item["text"]
        )
        if not _fits(root, case, limit):
            truncated = True
            break
        suite.append(case)
        added += 1
        errors += 1
    if not truncated:
        for nodeid in _ORDER:
            row = _RECORDS[nodeid]
            classname, name = _split_nodeid(nodeid)
            case = _testcase(
                classname, name, row["status"], row["message"], row["text"]
            )
            if not _fits(root, case, limit):
                truncated = True
                break
            suite.append(case)
            added += 1
            failures += 1 if row["status"] == "failed" else 0
            errors += 1 if row["status"] == "error" else 0
            skipped += 1 if row["status"] == "skipped" else 0
    suite.set("tests", str(added))
    suite.set("failures", str(failures))
    suite.set("errors", str(errors))
    suite.set("skipped", str(skipped))
    data = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    if len(data) > limit:
        minimal = ET.Element("testsuites")
        ET.SubElement(minimal, "testsuite", name="pytest", tests="0", failures="0", errors="0", skipped="0")
        data = ET.tostring(minimal, encoding="utf-8", xml_declaration=True)
        truncated = True
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data[:limit])
    if truncated:
        marker.write_text("junit report exceeded the configured byte budget", encoding="utf-8")
    else:
        marker.unlink(missing_ok=True)


def _message(report: object) -> tuple[str, str]:
    longrepr = getattr(report, "longrepr", None)
    text = str(longrepr or "")[:_MESSAGE_LIMIT]
    crash = getattr(longrepr, "reprcrash", None)
    message = str(getattr(crash, "message", "") or "").strip()
    if not message:
        message = next((line.strip() for line in text.splitlines() if line.strip()), "")
    return message[:1000], text


def _testcase(
    classname: str, name: str, status: str, message: str, text: str
) -> ET.Element:
    case = ET.Element("testcase", classname=classname, name=name)
    if status == "passed":
        return case
    tag = "skipped" if status == "skipped" else "failure" if status == "failed" else "error"
    node = ET.SubElement(case, tag, message=message[:1000])
    match = _IDENTIFIER.match(message)
    if match:
        node.set("type", match.group(1))
    node.text = text
    return case


def _fits(root: ET.Element, case: ET.Element, limit: int) -> bool:
    probe = ET.Element(root.tag)
    for child in root:
        probe.append(child)
    probe.append(case)
    return len(ET.tostring(probe, encoding="utf-8")) <= limit


def _split_nodeid(nodeid: str) -> tuple[str, str]:
    parts = nodeid.split("::")
    name = parts[-1] if parts else "unknown"
    classname = ".".join(parts[:-1]).replace("/", ".")
    if classname.endswith(".py"):
        classname = classname[:-3]
    return classname or "tests", name
