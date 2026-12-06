from __future__ import annotations

from typing import Any, Protocol

from test_foundry.domain.records import (
    AIConfig,
    AssistantRequestAuthorization,
    AssistantTask,
    BehaviorNode,
    Project,
    SourceRevision,
    TestCase,
    TestVersion,
    ValidationRun,
)


class Store(Protocol):
    def create_project(
        self, project: Project, defect: SourceRevision, fixed: SourceRevision
    ) -> Project: ...

    def get_project(self, project_id: str) -> Project | None: ...

    def list_projects(self) -> list[Project]: ...

    def get_revision(self, revision_id: str) -> SourceRevision | None: ...

    def list_revisions(self, project_id: str) -> list[SourceRevision]: ...

    def add_behavior(self, behavior: BehaviorNode) -> BehaviorNode: ...

    def get_behavior(self, behavior_id: str) -> BehaviorNode | None: ...

    def list_behaviors(self, project_id: str) -> list[BehaviorNode]: ...

    def create_case(self, case: TestCase, version: TestVersion, source_digest: str) -> TestCase: ...

    def get_case(self, case_id: str) -> TestCase | None: ...

    def list_cases(self, project_id: str) -> list[TestCase]: ...

    def list_versions(self, case_id: str) -> list[TestVersion]: ...

    def get_version(self, version_id: str) -> TestVersion | None: ...

    def save_version(
        self, case_id: str, expected_version: int, version: TestVersion
    ) -> TestCase: ...

    def recompute_case_status(self, case_id: str) -> str | None: ...

    def is_current_version(self, case_id: str, version_id: str) -> bool: ...

    def create_run(
        self,
        run: ValidationRun,
        *,
        expected_case_version: int | None = None,
        expected_test_sha256: str | None = None,
        expected_revision_digest: str | None = None,
        expected_project_revisions: tuple[str, str] | None = None,
    ) -> tuple[ValidationRun, bool]: ...

    def finish_run(self, run: ValidationRun) -> ValidationRun: ...

    def get_run(self, run_id: str) -> ValidationRun | None: ...

    def list_runs(self, project_id: str, case_id: str | None = None) -> list[ValidationRun]: ...

    def recover_interrupted_runs(self) -> int: ...

    def create_assistant_task(self, task: AssistantTask) -> AssistantTask: ...

    def update_assistant_task(self, task: AssistantTask) -> AssistantTask: ...

    def finish_assistant_task(
        self, task: AssistantTask, *, expected_status: str = "running"
    ) -> AssistantTask: ...

    def claim_assistant_task(self, task_id: str) -> tuple[AssistantTask | None, bool]: ...

    def authorize_assistant_validation(
        self,
        task_id: str,
        *,
        expected_generation: str,
        case_id: str,
        version_id: str,
        case_version: int,
        test_sha256: str,
        expected_revision_id: str,
        expected_revision_digest: str,
        mode: str,
        run_id: str,
        max_runs: int,
        expected_timeout_seconds: int | None = None,
        expected_command: str | None = None,
    ) -> Any: ...

    def mark_assistant_validation_started(
        self, task_id: str, *, step: int, run_id: str
    ) -> AssistantTask: ...

    def complete_assistant_validation(
        self, task_id: str, *, step: int, run_id: str, observation: dict[str, Any]
    ) -> AssistantTask: ...

    def authorize_assistant_request(
        self,
        task_id: str,
        *,
        expected_generation: str,
        trace_json: str,
        max_requests: int,
    ) -> AssistantRequestAuthorization: ...

    def get_ai_config_snapshot(self) -> tuple[AIConfig | None, str]: ...

    def cancel_assistant_task(self, task_id: str) -> bool: ...

    def recover_interrupted_tasks(self) -> int: ...

    def apply_assistant_task(
        self,
        task_id: str,
        case: TestCase,
        version: TestVersion,
        *,
        expected_version: int | None,
    ) -> tuple[TestCase, TestVersion]: ...

    def get_assistant_task(self, task_id: str) -> AssistantTask | None: ...

    def list_assistant_tasks(self, project_id: str) -> list[AssistantTask]: ...

    def get_ai_config(self) -> AIConfig | None: ...

    def save_ai_config(self, config: AIConfig) -> AIConfig: ...

    def delete_ai_config(self) -> None: ...

    def get_setting(self, key: str) -> str | None: ...

    def set_setting(self, key: str, value: str) -> None: ...
