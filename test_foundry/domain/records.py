from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class SourceFile:
    path: str
    content: str
    sha256: str


@dataclass(frozen=True)
class SourceRevision:
    id: str
    project_id: str
    label: str
    digest: str
    files: tuple[SourceFile, ...]
    created_at: str


@dataclass(frozen=True)
class Project:
    id: str
    name: str
    summary: str
    contract: str
    defect_revision_id: str
    fixed_revision_id: str
    created_at: str


@dataclass(frozen=True)
class BehaviorNode:
    id: str
    project_id: str
    parent_id: str | None
    title: str
    kind: str
    expected: str
    source_path: str
    source_line: int
    priority: str
    created_at: str


@dataclass(frozen=True)
class TestCase:
    id: str
    project_id: str
    behavior_id: str
    name: str
    current_version: int
    status: str
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class TestVersion:
    id: str
    case_id: str
    version: int
    content: str
    fixture_content: str
    repro_steps: str
    test_sha256: str
    source_digest: str
    note: str
    created_at: str


@dataclass(frozen=True)
class RunCase:
    nodeid: str
    status: str
    message: str
    failure_type: str = ""
    failure_text: str = ""


@dataclass(frozen=True)
class ValidationRun:
    id: str
    project_id: str
    case_id: str
    version_id: str
    revision_id: str
    mode: str
    status: str
    command: str
    exit_code: int | None
    duration_ms: int
    summary: str
    stdout: str
    stderr: str
    junit_xml: str
    run_key: str
    created_at: str
    finished_at: str | None
    cases: tuple[RunCase, ...] = field(default_factory=tuple)
    target_nodeids: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class AssistantTask:
    id: str
    project_id: str
    behavior_id: str
    revision_id: str
    status: str
    request_count: int
    context_json: str
    trace_json: str
    proposal_json: str
    applied_version_id: str | None
    created_at: str
    config_generation: str = "none"


@dataclass(frozen=True)
class AssistantRequestAuthorization:
    allowed: bool
    reason: str
    request_count: int
    config_generation: str


@dataclass(frozen=True)
class AssistantValidationAuthorization:
    allowed: bool
    reason: str
    step: int
    trace_json: str
    validation_count: int
    run_id: str | None = None


@dataclass(frozen=True)
class AIConfig:
    id: str
    base_url: str
    model: str
    encrypted_key: str
    verified_at: str | None
    updated_at: str
