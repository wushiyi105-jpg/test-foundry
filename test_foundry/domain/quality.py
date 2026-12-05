from __future__ import annotations

import ast
import hashlib
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass

from test_foundry.domain.records import RunCase

RUN_REPRODUCED = "reproduced"
RUN_PASSED = "passed"
RUN_UNEXPECTED_PASS = "unexpected_pass"
RUN_STILL_FAILING = "still_failing"
RUN_ERROR = "error"
RUN_QUEUED = "queued"
RUN_RUNNING = "running"
CASE_DRAFT = "draft"
CASE_CONFIRMED = "confirmed"
CASE_VERIFIED = "verified"


class ValidationError(ValueError):
    """A user-correctable validation error."""


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def clean_slug(value: str, *, field: str = "name") -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    if not slug:
        raise ValidationError(f"{field} must contain a letter or digit")
    return slug[:60]


def validate_python_test(content: str, *, max_bytes: int = 50_000) -> str:
    if not content.strip():
        raise ValidationError("test file cannot be empty")
    if len(content.encode("utf-8")) > max_bytes:
        raise ValidationError(f"test file exceeds {max_bytes} bytes")
    if "\x00" in content:
        raise ValidationError("test file contains a null byte")
    try:
        tree = ast.parse(content)
    except SyntaxError as exc:
        raise ValidationError(f"test file has invalid Python syntax: {exc.msg}") from exc
    tests = [
        node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")
    ]
    if not tests:
        raise ValidationError("test file must define at least one test_ function")
    return content


def validate_fixture(content: str, *, max_bytes: int = 20_000) -> str:
    if not content.strip():
        return ""
    if len(content.encode("utf-8")) > max_bytes:
        raise ValidationError(f"fixture file exceeds {max_bytes} bytes")
    if "\x00" in content:
        raise ValidationError("fixture file contains a null byte")
    try:
        ast.parse(content)
    except SyntaxError as exc:
        raise ValidationError(f"fixture file has invalid Python syntax: {exc.msg}") from exc
    return content


@dataclass(frozen=True)
class ParsedJUnit:
    cases: tuple[RunCase, ...]
    tests: int
    failures: int
    errors: int
    skipped: int


def parse_junit(xml_text: str) -> ParsedJUnit:
    if not xml_text.strip():
        return ParsedJUnit((), 0, 0, 0, 0)
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ValidationError("pytest did not return readable JUnit XML") from exc
    suites = [root] if root.tag == "testsuite" else list(root.findall("testsuite"))
    cases: list[RunCase] = []
    tests = failures = errors = skipped = 0
    for suite in suites:
        tests += int(suite.attrib.get("tests", "0"))
        failures += int(suite.attrib.get("failures", "0"))
        errors += int(suite.attrib.get("errors", "0"))
        skipped += int(suite.attrib.get("skipped", "0"))
        for item in suite.findall("testcase"):
            failure = item.find("failure")
            error = item.find("error")
            skip = item.find("skipped")
            if failure is not None:
                status, node = "failed", failure
            elif error is not None:
                status, node = "error", error
            elif skip is not None:
                status, node = "skipped", skip
            else:
                status, node = "passed", None
            message = "" if node is None else (node.attrib.get("message") or (node.text or ""))[:4000]
            classname = item.attrib.get("classname", "")
            name = item.attrib.get("name", "")
            nodeid = f"{classname}::{name}" if classname else name
            cases.append(RunCase(nodeid=nodeid, status=status, message=message))
    return ParsedJUnit(tuple(cases), tests, failures, errors, skipped)


def classify_run(mode: str, exit_code: int, parsed: ParsedJUnit) -> str:
    if parsed.errors:
        return RUN_ERROR
    failed_target = any(case.status in {"failed", "error"} for case in parsed.cases)
    if mode == "red":
        if exit_code != 0 and failed_target:
            return RUN_REPRODUCED
        if exit_code == 0 and not failed_target:
            return RUN_UNEXPECTED_PASS
        return RUN_ERROR
    if mode == "green":
        if exit_code == 0 and not failed_target:
            return RUN_PASSED
        if failed_target:
            return RUN_STILL_FAILING
        return RUN_ERROR
    raise ValidationError("mode must be red or green")


def summarize_run(status: str, parsed: ParsedJUnit) -> str:
    labels = {
        RUN_REPRODUCED: "目标断言在缺陷快照上按预期失败",
        RUN_PASSED: "同一测试在修复快照上通过",
        RUN_UNEXPECTED_PASS: "测试在缺陷快照上意外通过，未复现目标缺陷",
        RUN_STILL_FAILING: "同一测试在修复快照上仍然失败",
        RUN_ERROR: "测试收集或执行出错",
    }
    return (
        f"{labels.get(status, status)}；pytest 收集 {parsed.tests} 例，"
        f"失败 {parsed.failures}，错误 {parsed.errors}，跳过 {parsed.skipped}。"
    )
