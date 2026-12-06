"""Bounded JUnit XML sink used only inside the pytest subprocess.

pytest's own ``--junitxml`` writer opens the destination and writes without a
size limit.  This plugin instead collects reports under a single run-wide
budget and writes at most the byte budget supplied by the runner.  The budget
covers node ids, messages, exception text and collection errors, so a run with
many parameterized nodes cannot grow the in-memory report set without bound.
When the budget is exhausted, no further reports are retained and a sidecar
marker records the truncation; the runner then treats the report as unverified.

pytest still constructs its own ``longrepr`` objects before this plugin sees a
report.  This code avoids calling ``str(longrepr)`` on them and reads only the
short crash message, but pytest's internal construction is outside this
plugin's control and is not claimed to be a complete memory sandbox.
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
_NODEID_LIMIT = 4096
_MESSAGE_FIELD_LIMIT = 1000
_IDENTIFIER = re.compile(r"^([A-Za-z_][\w.]*):")


def _configured_limit() -> int:
    raw = os.environ.get("TF_JUNIT_LIMIT", "200000")
    try:
        return max(1024, int(raw))
    except ValueError:
        return 200000


_LIMIT = _configured_limit()
_REMAINING = _LIMIT
_TRUNCATED = False


def pytest_runtest_logreport(report: object) -> None:
    if _TRUNCATED:
        return
    raw_nodeid = getattr(report, "nodeid", "") or "unknown"
    nodeid = str(raw_nodeid)
    if len(nodeid) > _NODEID_LIMIT:
        _mark_truncated()
        return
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
    message, text, oversized = _message(report)
    if oversized:
        _mark_truncated()
    _store(nodeid, status, message, text)


def pytest_collectreport(report: object) -> None:
    if _TRUNCATED:
        return
    if not bool(getattr(report, "failed", False)):
        return
    raw_nodeid = getattr(report, "nodeid", "") or "collection"
    nodeid = str(raw_nodeid)
    if len(nodeid) > _NODEID_LIMIT:
        _mark_truncated()
        return
    message, text, oversized = _message(report)
    if oversized:
        _mark_truncated()
    _store_collection(nodeid, message, text)


def pytest_sessionfinish(session: object, exitstatus: int) -> None:
    del session, exitstatus
    raw_path = os.environ.get("TF_JUNIT_PATH", "").strip()
    if not raw_path:
        return
    path = Path(raw_path)
    marker = Path(raw_path + ".truncated")
    limit = _LIMIT
    root = ET.Element("testsuites")
    suite = ET.SubElement(root, "testsuite", name="pytest")
    added = 0
    failures = errors = skipped = 0
    truncated = _TRUNCATED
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
        marker.write_text(
            "junit report exceeded the configured collection or byte budget "
            f"(used={limit - max(0, _REMAINING)}, limit={limit})",
            encoding="utf-8",
        )
    else:
        marker.unlink(missing_ok=True)


def _store(nodeid: str, status: str, message: str, text: str) -> None:
    global _REMAINING, _TRUNCATED
    if _TRUNCATED:
        return
    cost = _cost(nodeid, message, text)
    row = _RECORDS.get(nodeid)
    if row is None:
        if cost > _REMAINING:
            _mark_truncated()
            return
        _REMAINING -= cost
        _RECORDS[nodeid] = {"status": status, "message": message, "text": text}
        _ORDER.append(nodeid)
        return
    old_cost = _cost(nodeid, row["message"], row["text"])
    delta = cost - old_cost
    if delta > _REMAINING:
        _mark_truncated()
        return
    promote = (
        status == "error"
        or (status == "failed" and row["status"] == "passed")
        or (row["status"] == "passed" and status == "skipped")
    )
    if promote:
        row["status"] = status
        row["message"] = message
        row["text"] = text
    _REMAINING -= max(0, delta)


def _store_collection(nodeid: str, message: str, text: str) -> None:
    global _REMAINING, _TRUNCATED
    if _TRUNCATED:
        return
    cost = _cost(nodeid, message, text)
    if cost > _REMAINING:
        _mark_truncated()
        return
    _REMAINING -= cost
    _COLLECTION_ERRORS.append(
        {"nodeid": nodeid, "message": message, "text": text}
    )


def _cost(nodeid: str, message: str, text: str) -> int:
    return (
        len(nodeid.encode("utf-8", "replace"))
        + len(message.encode("utf-8", "replace"))
        + len(text.encode("utf-8", "replace"))
        + 48
    )


def _mark_truncated() -> None:
    global _TRUNCATED
    _TRUNCATED = True


def _message(report: object) -> tuple[str, str, bool]:
    """Read a short message and bounded text without stringifying longrepr.

    pytest may already have built a complete ``longrepr``.  Calling ``str`` on
    an arbitrary representation would copy it in full, so only the crash
    message or an already-string collection error is read.
    """
    oversized = False
    longrepr = getattr(report, "longrepr", None)
    crash = getattr(longrepr, "reprcrash", None)
    message = getattr(crash, "message", "")
    if not isinstance(message, str):
        message = ""
    if len(message) > _MESSAGE_FIELD_LIMIT:
        oversized = True
    message = message[:_MESSAGE_FIELD_LIMIT]

    if isinstance(longrepr, str):
        text = longrepr
    elif message:
        text = message
    else:
        text = ""
    if len(text) > _MESSAGE_LIMIT:
        oversized = True
        text = text[:_MESSAGE_LIMIT]

    if not message:
        message = next((line.strip() for line in text.splitlines() if line.strip()), "")
    return message[:_MESSAGE_FIELD_LIMIT], text, oversized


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
