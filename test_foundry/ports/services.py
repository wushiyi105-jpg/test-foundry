from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from test_foundry.domain.records import SourceFile, SourceRevision


class SourceImporter(Protocol):
    def import_revision(
        self, *, project_id: str, label: str, relative_path: str, revision_id: str
    ) -> SourceRevision: ...


@dataclass(frozen=True)
class ExecutionResult:
    exit_code: int
    duration_ms: int
    stdout: str
    stderr: str
    junit_xml: str
    timed_out: bool = False
    stdout_truncated: bool = False
    stderr_truncated: bool = False
    junit_truncated: bool = False
    process_tree_terminated: bool = False
    process_tree_incomplete: bool = False


class PytestRunner(Protocol):
    command: str

    def run(
        self,
        *,
        files: tuple[SourceFile, ...],
        test_content: str,
        fixture_content: str,
        target_name: str,
        target_nodes: tuple[str, ...] = (),
    ) -> ExecutionResult: ...


class ModelClient(Protocol):
    def complete_json(
        self, *, messages: list[dict[str, str]], schema_name: str
    ) -> dict[str, object]: ...
