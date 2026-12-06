from __future__ import annotations

import json
import threading
from dataclasses import replace

import pytest

from test_foundry.adapters.db import ProjectRow, SourceRevisionRow
from test_foundry.app.assistant import AssistantService
from test_foundry.domain.quality import ValidationError, validation_plan_digest
from test_foundry.domain.records import AIConfig, RunCase, ValidationRun
from test_foundry.ports.services import ModelClient
from tests.conftest import (
    PROPOSAL,
    BranchModel,
    ScriptedModel,
    add_behavior,
    add_case,
    make_project,
)


def make_assistant(service, model: ModelClient, generation=None) -> AssistantService:
    return AssistantService(
        store=service.store,
        settings=service.settings,
        model_factory=lambda _config: model,
        config_generation=generation,
        validation_service=service,
    )


def plan_tool(tool: str, arguments: dict | None = None) -> dict:
    return {
        "action": "tool",
        "tool": tool,
        "arguments": arguments or {},
        "reason": f"read {tool}",
    }


def set_project_revisions(
    service,
    project_id: str,
    *,
    red_revision_id: str | None = None,
    green_revision_id: str | None = None,
) -> None:
    with service.store.db.session() as session:
        row = session.get(ProjectRow, project_id)
        assert row is not None
        if red_revision_id is not None:
            row.defect_revision_id = red_revision_id
        if green_revision_id is not None:
            row.fixed_revision_id = green_revision_id


def set_revision_digest(service, revision_id: str, digest: str) -> None:
    with service.store.db.session() as session:
        row = session.get(SourceRevisionRow, revision_id)
        assert row is not None
        row.digest = digest


def test_prepare_shows_scope_without_calling_model(service):
    project = make_project(service)
    behavior = add_behavior(service, project)
    model = ScriptedModel([])
    assistant = make_assistant(service, model)
    task = assistant.prepare_task(
        project_id=project.id,
        behavior_id=behavior.id,
        revision_id=project.defect_revision_id,
    )
    assert task.status == "prepared"
    assert task.request_count == 0
    assert model.calls == []
    preview = assistant.preview(task)
    assert any("shipping.py" in item for item in preview["files"])
    assert "3000" in preview["source_excerpt"] or "5_000" in preview["source_excerpt"]


def test_full_plan_trace_generates_candidate_and_applies(service):
    project = make_project(service)
    behavior = add_behavior(service, project)
    model = ScriptedModel(
        [
            plan_tool("read_behavior"),
            plan_tool("search_existing_tests"),
            {"action": "finish", "reason": "evidence sufficient"},
            json.loads(json.dumps(PROPOSAL)),
        ]
    )
    assistant = make_assistant(service, model)
    task = assistant.prepare_task(
        project_id=project.id,
        behavior_id=behavior.id,
        revision_id=project.defect_revision_id,
    )
    completed = assistant.execute_task(task.id)
    assert completed.status == "completed"
    assert completed.request_count == 4
    trace = json.loads(completed.trace_json)
    assert [item["type"] for item in trace] == ["tool", "tool", "finish"]
    assert trace[0]["tool"] == "read_behavior"
    proposal = json.loads(completed.proposal_json)
    assert proposal["judgment"]["refs"]
    assert "assert" in proposal["generated"]["test_content"]

    version_id, action = assistant.apply_task(task.id, service)
    assert action == "draft_new"
    version = service.store.get_version(version_id)
    assert version is not None
    case = service.store.get_case(version.case_id)
    assert case is not None
    assert case.current_version == 1
    same_version, same_action = assistant.apply_task(task.id, service)
    assert (same_version, same_action) == (version_id, "already_applied")


def test_tool_result_changes_next_tool(service):
    project_empty = make_project(service)
    behavior_empty = add_behavior(service, project_empty)
    model_empty = BranchModel()
    assistant_empty = make_assistant(service, model_empty)
    task_empty = assistant_empty.prepare_task(
        project_id=project_empty.id,
        behavior_id=behavior_empty.id,
        revision_id=project_empty.defect_revision_id,
    )
    done_empty = assistant_empty.execute_task(task_empty.id)
    trace_empty = json.loads(done_empty.trace_json)
    assert trace_empty[1]["tool"] == "read_source_span"

    project_existing = make_project(service)
    behavior_existing = add_behavior(service, project_existing)
    add_case(service, project_existing, behavior_existing.id)
    model_existing = BranchModel()
    assistant_existing = make_assistant(service, model_existing)
    task_existing = assistant_existing.prepare_task(
        project_id=project_existing.id,
        behavior_id=behavior_existing.id,
        revision_id=project_existing.defect_revision_id,
    )
    done_existing = assistant_existing.execute_task(task_existing.id)
    trace_existing = json.loads(done_existing.trace_json)
    assert trace_existing[1]["tool"] == "read_contract"
    assert trace_existing[1]["tool"] != trace_empty[1]["tool"]


def test_unregistered_tool_is_rejected_and_task_stays_error(service):
    project = make_project(service)
    behavior = add_behavior(service, project)
    model = ScriptedModel(
        [{"action": "tool", "tool": "run_shell", "arguments": {"cmd": "rm -rf /"}, "reason": "bad"}]
    )
    assistant = make_assistant(service, model)
    task = assistant.prepare_task(
        project_id=project.id,
        behavior_id=behavior.id,
        revision_id=project.defect_revision_id,
    )
    with pytest.raises(ValidationError, match="未登记"):
        assistant.execute_task(task.id)
    assert service.store.get_assistant_task(task.id).status == "error"


def test_invalid_reference_rejects_candidate(service):
    project = make_project(service)
    behavior = add_behavior(service, project)
    bad = json.loads(json.dumps(PROPOSAL))
    bad["explanation"]["refs"] = ["src/demo_shop/shipping.py:999-1000"]
    model = ScriptedModel([{"action": "finish", "reason": "done"}, bad])
    assistant = make_assistant(service, model)
    task = assistant.prepare_task(
        project_id=project.id,
        behavior_id=behavior.id,
        revision_id=project.defect_revision_id,
    )
    with pytest.raises(ValidationError, match="无效行段"):
        assistant.execute_task(task.id)
    assert service.store.get_assistant_task(task.id).status == "error"


def test_missing_refs_rejects_candidate(service):
    project = make_project(service)
    behavior = add_behavior(service, project)
    bad = json.loads(json.dumps(PROPOSAL))
    bad["judgment"]["findings"][0]["refs"] = []
    model = ScriptedModel([{"action": "finish", "reason": "done"}, bad])
    assistant = make_assistant(service, model)
    task = assistant.prepare_task(
        project_id=project.id,
        behavior_id=behavior.id,
        revision_id=project.defect_revision_id,
    )
    with pytest.raises(ValidationError, match="非空来源"):
        assistant.execute_task(task.id)


def test_planner_must_finish_within_budget(service):
    project = make_project(service)
    behavior = add_behavior(service, project)
    model = ScriptedModel(
        [
            plan_tool("read_behavior"),
            plan_tool("search_existing_tests"),
            plan_tool("read_contract"),
        ]
    )
    assistant = make_assistant(service, model)
    task = assistant.prepare_task(
        project_id=project.id,
        behavior_id=behavior.id,
        revision_id=project.defect_revision_id,
    )
    with pytest.raises(ValidationError, match="步数预算"):
        assistant.execute_task(task.id)
    assert service.store.get_assistant_task(task.id).status == "error"


def test_apply_revises_existing_case_and_checks_version(service):
    project = make_project(service)
    behavior = add_behavior(service, project)
    case = add_case(service, project, behavior.id)
    model = ScriptedModel(
        [
            {"action": "finish", "reason": "done"},
            json.loads(json.dumps(PROPOSAL)),
        ]
    )
    assistant = make_assistant(service, model)
    task = assistant.prepare_task(
        project_id=project.id,
        behavior_id=behavior.id,
        revision_id=project.defect_revision_id,
        target_case_id=case.id,
    )
    assistant.execute_task(task.id)
    version_id, action = assistant.apply_task(task.id, service)
    assert action == "revise_existing"
    assert service.store.get_case(case.id).current_version == 2
    assert service.store.get_version(version_id).version == 2


def test_apply_rejects_stale_target_version(service):
    project = make_project(service)
    behavior = add_behavior(service, project)
    case = add_case(service, project, behavior.id)
    model = ScriptedModel(
        [
            {"action": "finish", "reason": "done"},
            json.loads(json.dumps(PROPOSAL)),
        ]
    )
    assistant = make_assistant(service, model)
    task = assistant.prepare_task(
        project_id=project.id,
        behavior_id=behavior.id,
        revision_id=project.defect_revision_id,
        target_case_id=case.id,
    )
    assistant.execute_task(task.id)
    service.save_version(
        case_id=case.id,
        expected_version=1,
        content=PROPOSAL["generated"]["test_content"] + "# concurrent\n",
        fixture_content=PROPOSAL["generated"]["fixture_content"],
        repro_steps="pytest",
        note="someone else",
    )
    with pytest.raises(ValidationError, match="已更新"):
        assistant.apply_task(task.id, service)
    assert service.store.get_case(case.id).current_version == 2


def test_read_source_span_rejects_out_of_scope_path(service):
    project = make_project(service)
    behavior = add_behavior(service, project)
    model = ScriptedModel(
        [
            plan_tool(
                "read_source_span",
                {"path": "src/secret.py", "start": 1, "end": 5},
            )
        ]
    )
    assistant = make_assistant(service, model)
    task = assistant.prepare_task(
        project_id=project.id,
        behavior_id=behavior.id,
        revision_id=project.defect_revision_id,
    )
    with pytest.raises(ValidationError, match="未授权文件"):
        assistant.execute_task(task.id)


def test_config_generation_is_checked_before_every_request(service):
    project = make_project(service)
    behavior = add_behavior(service, project)
    service.store.save_ai_config(
        AIConfig("default", "https://old.example/v1", "old", "cipher", None, "g1")
    )

    class SwitchingModel:
        def __init__(self):
            self.calls = 0

        def complete_json(self, *, messages, schema_name):
            self.calls += 1
            service.store.save_ai_config(
                AIConfig("default", "https://new.example/v1", "new", "cipher2", None, "g2")
            )
            return plan_tool("read_behavior")

    model = SwitchingModel()
    assistant = make_assistant(service, model)
    task = assistant.prepare_task(
        project_id=project.id,
        behavior_id=behavior.id,
        revision_id=project.defect_revision_id,
    )
    with pytest.raises(ValidationError, match="配置已更改"):
        assistant.execute_task(task.id)
    saved = service.store.get_assistant_task(task.id)
    assert saved.status == "cancelled"
    assert saved.request_count == 1
    assert model.calls == 1


def test_cancel_between_client_creation_and_send_permit_prevents_send(service):
    project = make_project(service)
    behavior = add_behavior(service, project)
    ready = threading.Event()
    release = threading.Event()
    errors: list[BaseException] = []

    class RecordingModel:
        def __init__(self):
            self.calls = 0

        def complete_json(self, *, messages, schema_name):
            self.calls += 1
            return {"action": "finish", "reason": "done"}

    model = RecordingModel()

    def factory(_config):
        ready.set()
        assert release.wait(5)
        return model

    assistant = AssistantService(
        store=service.store,
        settings=service.settings,
        model_factory=factory,
    )
    task = assistant.prepare_task(
        project_id=project.id,
        behavior_id=behavior.id,
        revision_id=project.defect_revision_id,
    )

    def run() -> None:
        try:
            assistant.execute_task(task.id)
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=run)
    thread.start()
    assert ready.wait(5)
    assert assistant.cancel_task(task.id) is True
    release.set()
    thread.join(5)
    assert not thread.is_alive()
    assert isinstance(errors[0], ValidationError)
    assert "取消" in str(errors[0])
    assert model.calls == 0
    saved = service.store.get_assistant_task(task.id)
    assert saved.status == "cancelled"
    assert saved.request_count == 0


def test_config_change_between_client_creation_and_send_permit_prevents_send(service):
    project = make_project(service)
    behavior = add_behavior(service, project)
    service.store.save_ai_config(
        AIConfig("default", "https://old.example/v1", "old", "cipher", None, "g1")
    )
    ready = threading.Event()
    release = threading.Event()
    errors: list[BaseException] = []

    class RecordingModel:
        def __init__(self):
            self.calls = 0

        def complete_json(self, *, messages, schema_name):
            self.calls += 1
            return {"action": "finish", "reason": "done"}

    model = RecordingModel()

    def factory(_config):
        ready.set()
        assert release.wait(5)
        return model

    assistant = AssistantService(
        store=service.store,
        settings=service.settings,
        model_factory=factory,
    )
    task = assistant.prepare_task(
        project_id=project.id,
        behavior_id=behavior.id,
        revision_id=project.defect_revision_id,
    )

    def run() -> None:
        try:
            assistant.execute_task(task.id)
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=run)
    thread.start()
    assert ready.wait(5)
    service.store.save_ai_config(
        AIConfig("default", "https://new.example/v1", "new", "cipher2", None, "g2")
    )
    release.set()
    thread.join(5)
    assert not thread.is_alive()
    assert isinstance(errors[0], ValidationError)
    assert "配置已更改" in str(errors[0])
    assert model.calls == 0
    saved = service.store.get_assistant_task(task.id)
    assert saved.status == "cancelled"
    assert saved.request_count == 0


def test_cancel_wins_over_a_late_model_completion(service):
    project = make_project(service)
    behavior = add_behavior(service, project)
    holder: dict[str, object] = {}

    class CancellingModel:
        def __init__(self):
            self.calls = 0

        def complete_json(self, *, messages, schema_name):
            self.calls += 1
            if schema_name == "test_proposal":
                holder["assistant"].cancel_task(holder["task"].id)  # type: ignore[union-attr]
            if schema_name == "plan_step":
                return {"action": "finish", "reason": "done"}
            return json.loads(json.dumps(PROPOSAL))

    assistant = make_assistant(service, CancellingModel())
    task = assistant.prepare_task(
        project_id=project.id,
        behavior_id=behavior.id,
        revision_id=project.defect_revision_id,
    )
    holder.update(assistant=assistant, task=task)
    with pytest.raises(ValidationError, match="取消"):
        assistant.execute_task(task.id)
    saved = service.store.get_assistant_task(task.id)
    assert saved.status == "cancelled"
    assert saved.proposal_json == "{}"


def test_failed_model_attempt_is_counted(service):
    project = make_project(service)
    behavior = add_behavior(service, project)

    class FailingModel:
        def complete_json(self, *, messages, schema_name):
            raise RuntimeError("network down")

    assistant = make_assistant(service, FailingModel())
    task = assistant.prepare_task(
        project_id=project.id,
        behavior_id=behavior.id,
        revision_id=project.defect_revision_id,
    )
    with pytest.raises(RuntimeError, match="network down"):
        assistant.execute_task(task.id)
    saved = service.store.get_assistant_task(task.id)
    assert saved.status == "error"
    assert saved.request_count == 1


def test_retry_keeps_cumulative_request_count_and_trace(service):
    project = make_project(service)
    behavior = add_behavior(service, project)

    class FailingModel:
        def complete_json(self, *, messages, schema_name):
            raise RuntimeError("network down")

    first = make_assistant(service, FailingModel())
    task = first.prepare_task(
        project_id=project.id,
        behavior_id=behavior.id,
        revision_id=project.defect_revision_id,
    )
    with pytest.raises(RuntimeError):
        first.execute_task(task.id)

    model = ScriptedModel(
        [
            {"action": "finish", "reason": "done"},
            json.loads(json.dumps(PROPOSAL)),
        ]
    )
    second = make_assistant(service, model)
    completed = second.execute_task(task.id)
    assert completed.status == "completed"
    assert completed.request_count == 3
    trace = json.loads(completed.trace_json)
    assert trace[0]["type"] == "error"
    assert trace[-1]["type"] == "finish"
    assert len(model.calls) == 2


def test_retry_cannot_exceed_cumulative_request_budget(service):
    project = make_project(service)
    behavior = add_behavior(service, project)

    class FailingModel:
        def complete_json(self, *, messages, schema_name):
            raise RuntimeError("network down")

    first = make_assistant(service, FailingModel())
    task = first.prepare_task(
        project_id=project.id,
        behavior_id=behavior.id,
        revision_id=project.defect_revision_id,
    )
    with pytest.raises(RuntimeError):
        first.execute_task(task.id)

    class NoMoreModel:
        def __init__(self):
            self.calls = 0

        def complete_json(self, *, messages, schema_name):
            self.calls += 1
            return {"action": "finish", "reason": "done"}

    model = NoMoreModel()
    second = AssistantService(
        store=service.store,
        settings=replace(service.settings, max_model_requests=2),
        model_factory=lambda _config: model,
    )
    with pytest.raises(ValidationError, match="预算"):
        second.execute_task(task.id)
    saved = service.store.get_assistant_task(task.id)
    assert saved.status == "error"
    assert saved.request_count == 2
    assert model.calls == 1

class FakeValidationService:
    def __init__(self, statuses: dict[str, str] | None = None) -> None:
        self.statuses = statuses or {"red": "reproduced", "green": "passed"}
        self.calls: list[dict[str, object]] = []

    def start_run(self, **kwargs):
        self.calls.append(dict(kwargs))
        mode = str(kwargs["mode"])
        status = self.statuses[mode]
        run = ValidationRun(
            id="run-" + mode,
            project_id=str(kwargs["project_id"]),
            case_id=str(kwargs["case_id"]),
            version_id=str(kwargs["version_id"]),
            revision_id=str(kwargs["revision_id"]),
            mode=mode,
            status=status,
            command="pytest generated",
            exit_code=1 if mode == "red" else 0,
            duration_ms=12,
            summary=status,
            stdout="",
            stderr="",
            junit_xml="",
            run_key=str(kwargs["run_key"]),
            created_at="2026-12-06T00:00:00+00:00",
            finished_at="2026-12-06T00:00:01+00:00",
            cases=(RunCase("tests.test_regression::test_boundary", "failed" if mode == "red" else "passed", ""),),
            target_nodeids=("test_boundary",),
        )
        return run, True


def test_authorized_validation_tool_feeds_red_then_green_and_records_runs(service):
    project = make_project(service)
    behavior = add_behavior(service, project)
    case = add_case(service, project, behavior.id)
    fake = FakeValidationService()
    model = ScriptedModel(
        [
            plan_tool("validate_candidate", {"case_id": case.id, "version_id": service.store.list_versions(case.id)[0].id, "mode": "red"}),
            plan_tool("validate_candidate", {"case_id": case.id, "version_id": service.store.list_versions(case.id)[0].id, "mode": "green"}),
            {"action": "finish", "reason": "red и green observed"},
            json.loads(json.dumps(PROPOSAL)),
        ]
    )
    assistant = make_assistant(service, model)
    assistant.validation_service = fake
    task = assistant.prepare_task(
        project_id=project.id,
        behavior_id=behavior.id,
        revision_id=project.defect_revision_id,
        target_case_id=case.id,
        validation_authorized=True,
    )
    completed = assistant.execute_task(task.id)
    trace = json.loads(completed.trace_json)
    assert [item["type"] for item in trace] == ["validation", "validation", "finish"]
    assert [item["observation"]["status"] for item in trace[:2]] == ["reproduced", "passed"]
    assert len(fake.calls) == 2
    assert [item["mode"] for item in fake.calls] == ["red", "green"]
    assert all(item["run_key"].startswith("assistant:") for item in fake.calls)
    assert len({str(item["run_key"]) for item in fake.calls}) == 2
    assert all(len(str(item["run_key"])) <= 80 for item in fake.calls)


def test_validation_tool_is_denied_without_user_authorization(service):
    project = make_project(service)
    behavior = add_behavior(service, project)
    case = add_case(service, project, behavior.id)
    version_id = service.store.list_versions(case.id)[0].id
    fake = FakeValidationService()
    model = ScriptedModel(
        [
            plan_tool("validate_candidate", {"case_id": case.id, "version_id": version_id, "mode": "red"}),
            {"action": "finish", "reason": "denied; finish without running"},
            json.loads(json.dumps(PROPOSAL)),
        ]
    )
    assistant = make_assistant(service, model)
    assistant.validation_service = fake
    task = assistant.prepare_task(
        project_id=project.id,
        behavior_id=behavior.id,
        revision_id=project.defect_revision_id,
        target_case_id=case.id,
        validation_authorized=False,
    )
    completed = assistant.execute_task(task.id)
    trace = json.loads(completed.trace_json)
    assert trace[0]["type"] == "tool"
    assert trace[0]["observation"]["allowed"] is False
    assert "未授权" in trace[0]["observation"]["reason"]
    assert fake.calls == []


def test_validation_tool_rejects_a_different_case_than_the_confirmed_target(service):
    project = make_project(service)
    behavior = add_behavior(service, project)
    case = add_case(service, project, behavior.id)
    other = add_case(service, project, behavior.id)
    fake = FakeValidationService()
    model = ScriptedModel(
        [
            plan_tool(
                "validate_candidate",
                {
                    "case_id": other.id,
                    "version_id": service.store.list_versions(other.id)[0].id,
                    "mode": "red",
                },
            ),
            {"action": "finish", "reason": "the unconfirmed target was rejected"},
            json.loads(json.dumps(PROPOSAL)),
        ]
    )
    assistant = make_assistant(service, model)
    assistant.validation_service = fake
    task = assistant.prepare_task(
        project_id=project.id,
        behavior_id=behavior.id,
        revision_id=project.defect_revision_id,
        target_case_id=case.id,
        validation_authorized=True,
    )
    completed = assistant.execute_task(task.id)
    trace = json.loads(completed.trace_json)
    assert trace[0]["type"] == "tool"
    assert trace[0]["observation"]["status"] == "rejected"
    assert "目标测试版本" in trace[0]["observation"]["reason"]
    assert fake.calls == []


def test_validation_observation_changes_follow_up_tool(service):
    project = make_project(service)
    behavior = add_behavior(service, project)
    case = add_case(service, project, behavior.id)
    version_id = service.store.list_versions(case.id)[0].id
    fake = FakeValidationService({"red": "unexpected_pass", "green": "passed"})
    model = ScriptedModel(
        [
            plan_tool("validate_candidate", {"case_id": case.id, "version_id": version_id, "mode": "red"}),
            plan_tool("read_source_span", {"path": "src/demo_shop/shipping.py", "start": 1, "end": 10}),
            {"action": "finish", "reason": "unexpected pass checked"},
            json.loads(json.dumps(PROPOSAL)),
        ]
    )
    assistant = make_assistant(service, model)
    assistant.validation_service = fake
    task = assistant.prepare_task(
        project_id=project.id,
        behavior_id=behavior.id,
        revision_id=project.defect_revision_id,
        target_case_id=case.id,
        validation_authorized=True,
    )
    completed = assistant.execute_task(task.id)
    trace = json.loads(completed.trace_json)
    assert [item["type"] for item in trace] == ["validation", "tool", "finish"]
    assert trace[0]["observation"]["status"] == "unexpected_pass"
    assert trace[1]["tool"] == "read_source_span"


def test_confirmation_preview_includes_version_digests_command_and_limits(service):
    project = make_project(service)
    behavior = add_behavior(service, project)
    case = add_case(service, project, behavior.id)
    assistant = make_assistant(service, ScriptedModel([]))
    task = assistant.prepare_task(
        project_id=project.id,
        behavior_id=behavior.id,
        revision_id=project.defect_revision_id,
        target_case_id=case.id,
        validation_authorized=True,
    )
    preview = assistant.preview(task)
    plan = preview["validation_plan"]
    version = service.store.list_versions(case.id)[0]
    assert plan["case_id"] == case.id
    assert plan["version_id"] == version.id
    assert plan["version"] == case.current_version
    assert plan["test_sha256"] == version.test_sha256
    assert plan["red_revision_digest"]
    assert plan["green_revision_digest"]
    assert len(plan["plan_digest"]) == 64
    assert plan["plan_digest"] == validation_plan_digest(plan)
    assert plan["max_runs"] == service.settings.max_validation_runs
    assert plan["timeout_seconds"] == service.settings.run_timeout_seconds
    assert "pytest" in plan["command"]
    assert "临时工作区" in plan["write_scope"]
    assert "复制选定快照" in plan["write_scope"]
    assert "不是文件系统沙箱" in plan["write_scope"]
    assert "不隔离网络" in plan["network"]
    assert "仍可能访问外网" in plan["network"]
    assert "只运行你信任的代码" in plan["network"]
    assert "不访问模型或外网" not in plan["network"]


@pytest.mark.parametrize("mode,changed_pointer", [("red", "defect"), ("green", "fixed")])
def test_confirmed_plan_rejects_changed_snapshot_pointer_before_runner(
    service, mode, changed_pointer
):
    project = make_project(service)
    behavior = add_behavior(service, project)
    case = add_case(service, project, behavior.id)
    version_id = service.store.list_versions(case.id)[0].id
    fake = FakeValidationService()
    assistant = make_assistant(
        service,
        ScriptedModel(
            [
                plan_tool(
                    "validate_candidate",
                    {"case_id": case.id, "version_id": version_id, "mode": mode},
                ),
                {"action": "finish", "reason": "snapshot change observed"},
                json.loads(json.dumps(PROPOSAL)),
            ]
        ),
    )
    assistant.validation_service = fake
    task = assistant.prepare_task(
        project_id=project.id,
        behavior_id=behavior.id,
        revision_id=project.defect_revision_id,
        target_case_id=case.id,
        validation_authorized=True,
    )
    if changed_pointer == "defect":
        set_project_revisions(service, project.id, red_revision_id=project.fixed_revision_id)
    else:
        set_project_revisions(service, project.id, green_revision_id=project.defect_revision_id)
    completed = assistant.execute_task(task.id)
    trace = json.loads(completed.trace_json)
    assert trace[0]["type"] == "tool"
    assert trace[0]["observation"]["status"] == "rejected"
    assert "快照" in trace[0]["observation"]["reason"]
    assert fake.calls == []


def test_confirmed_plan_rejects_changed_snapshot_digest_before_runner(service):
    project = make_project(service)
    behavior = add_behavior(service, project)
    case = add_case(service, project, behavior.id)
    version_id = service.store.list_versions(case.id)[0].id
    fake = FakeValidationService()
    assistant = make_assistant(
        service,
        ScriptedModel(
            [
                plan_tool(
                    "validate_candidate",
                    {"case_id": case.id, "version_id": version_id, "mode": "red"},
                ),
                {"action": "finish", "reason": "digest change observed"},
                json.loads(json.dumps(PROPOSAL)),
            ]
        ),
    )
    assistant.validation_service = fake
    task = assistant.prepare_task(
        project_id=project.id,
        behavior_id=behavior.id,
        revision_id=project.defect_revision_id,
        target_case_id=case.id,
        validation_authorized=True,
    )
    set_revision_digest(service, project.defect_revision_id, "f" * 64)
    completed = assistant.execute_task(task.id)
    trace = json.loads(completed.trace_json)
    assert trace[0]["observation"]["status"] == "rejected"
    assert "摘要" in trace[0]["observation"]["reason"]
    assert fake.calls == []


def test_confirmed_plan_rejects_changed_resource_limit_before_runner(service):
    project = make_project(service)
    behavior = add_behavior(service, project)
    case = add_case(service, project, behavior.id)
    version_id = service.store.list_versions(case.id)[0].id
    fake = FakeValidationService()
    assistant = make_assistant(
        service,
        ScriptedModel(
            [
                plan_tool(
                    "validate_candidate",
                    {"case_id": case.id, "version_id": version_id, "mode": "red"},
                ),
                {"action": "finish", "reason": "resource change observed"},
                json.loads(json.dumps(PROPOSAL)),
            ]
        ),
    )
    assistant.validation_service = fake
    task = assistant.prepare_task(
        project_id=project.id,
        behavior_id=behavior.id,
        revision_id=project.defect_revision_id,
        target_case_id=case.id,
        validation_authorized=True,
    )
    assistant.settings = replace(
        assistant.settings,
        run_timeout_seconds=assistant.settings.run_timeout_seconds + 1,
    )
    completed = assistant.execute_task(task.id)
    trace = json.loads(completed.trace_json)
    assert trace[0]["observation"]["status"] == "rejected"
    assert "预算" in trace[0]["observation"]["reason"] or "超时" in trace[0]["observation"]["reason"]
    assert fake.calls == []


def test_confirmed_plan_transaction_rejects_pointer_changed_at_barrier(service):
    project = make_project(service)
    behavior = add_behavior(service, project)
    case = add_case(service, project, behavior.id)
    version = service.store.list_versions(case.id)[0]
    assistant = make_assistant(service, ScriptedModel([]))
    task = assistant.prepare_task(
        project_id=project.id,
        behavior_id=behavior.id,
        revision_id=project.defect_revision_id,
        target_case_id=case.id,
        validation_authorized=True,
    )
    claimed, won = service.store.claim_assistant_task(task.id)
    assert won and claimed is not None
    plan = json.loads(claimed.context_json)["validation_plan"]
    revision = service.store.get_revision(project.defect_revision_id)
    assert revision is not None
    barrier = threading.Barrier(2)
    changed = threading.Event()
    results = []

    def change_pointer() -> None:
        barrier.wait(5)
        set_project_revisions(service, project.id, red_revision_id=project.fixed_revision_id)
        changed.set()

    def authorize() -> None:
        barrier.wait(5)
        assert changed.wait(5)
        results.append(
            service.store.authorize_assistant_validation(
                task.id,
                expected_generation=claimed.config_generation,
                case_id=case.id,
                version_id=version.id,
                case_version=case.current_version,
                test_sha256=version.test_sha256,
                expected_revision_id=project.defect_revision_id,
                expected_revision_digest=revision.digest,
                mode="red",
                run_id="run-barrier",
                max_runs=plan["max_runs"],
                expected_timeout_seconds=plan["timeout_seconds"],
                expected_command=plan["command"],
            )
        )

    threads = [
        threading.Thread(target=change_pointer),
        threading.Thread(target=authorize),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
    assert len(results) == 1
    assert results[0].allowed is False
    assert results[0].reason == "invalid_target"


def test_cancel_after_start_marker_preserves_started_run_semantics(service, monkeypatch):
    project = make_project(service)
    behavior = add_behavior(service, project)
    case = add_case(service, project, behavior.id)
    version_id = service.store.list_versions(case.id)[0].id
    fake = FakeValidationService()
    assistant = make_assistant(
        service,
        ScriptedModel(
            [
                plan_tool(
                    "validate_candidate",
                    {"case_id": case.id, "version_id": version_id, "mode": "red"},
                ),
                {"action": "finish", "reason": "cancel after marker observed"},
                json.loads(json.dumps(PROPOSAL)),
            ]
        ),
    )
    assistant.validation_service = fake
    task = assistant.prepare_task(
        project_id=project.id,
        behavior_id=behavior.id,
        revision_id=project.defect_revision_id,
        target_case_id=case.id,
        validation_authorized=True,
    )
    original_mark = service.store.mark_assistant_validation_started

    def mark_then_cancel_after(task_id: str, *, step: int, run_id: str):
        marked = original_mark(task_id, step=step, run_id=run_id)
        assistant.cancel_task(task_id)
        return marked

    monkeypatch.setattr(service.store, "mark_assistant_validation_started", mark_then_cancel_after)
    with pytest.raises(ValidationError, match="取消"):
        assistant.execute_task(task.id)
    assert len(fake.calls) == 1
    saved = service.store.get_assistant_task(task.id)
    assert saved.status == "cancelled"
    trace = json.loads(saved.trace_json)
    terminal = [item for item in trace if item.get("type") == "validation"]
    assert terminal and terminal[0]["observation"]["status"] == "reproduced"


def test_cancel_during_plan_call_prevents_the_returned_tool(service):
    project = make_project(service)
    behavior = add_behavior(service, project)
    holder: dict[str, object] = {}

    class CancellingPlanModel:
        def __init__(self) -> None:
            self.calls = 0

        def complete_json(self, *, messages, schema_name):
            self.calls += 1
            holder["assistant"].cancel_task(holder["task"].id)  # type: ignore[union-attr]
            return plan_tool("read_behavior")

    assistant = make_assistant(service, CancellingPlanModel())
    task = assistant.prepare_task(
        project_id=project.id,
        behavior_id=behavior.id,
        revision_id=project.defect_revision_id,
    )
    holder.update(assistant=assistant, task=task)
    with pytest.raises(ValidationError, match="取消"):
        assistant.execute_task(task.id)
    saved = service.store.get_assistant_task(task.id)
    assert saved.status == "cancelled"
    assert saved.trace_json == "[]"


def test_cancel_during_plan_call_prevents_authorized_validation(service):
    project = make_project(service)
    behavior = add_behavior(service, project)
    case = add_case(service, project, behavior.id)
    version_id = service.store.list_versions(case.id)[0].id
    fake = FakeValidationService()
    holder: dict[str, object] = {}

    class CancellingPlanModel:
        def complete_json(self, *, messages, schema_name):
            holder["assistant"].cancel_task(holder["task"].id)  # type: ignore[union-attr]
            return plan_tool(
                "validate_candidate",
                {"case_id": case.id, "version_id": version_id, "mode": "red"},
            )

    assistant = make_assistant(service, CancellingPlanModel())
    assistant.validation_service = fake
    task = assistant.prepare_task(
        project_id=project.id,
        behavior_id=behavior.id,
        revision_id=project.defect_revision_id,
        target_case_id=case.id,
        validation_authorized=True,
    )
    holder.update(assistant=assistant, task=task)
    with pytest.raises(ValidationError, match="取消"):
        assistant.execute_task(task.id)
    assert fake.calls == []
    assert service.store.get_assistant_task(task.id).status == "cancelled"


def test_cancel_between_reservation_and_start_prevents_runner(service, monkeypatch):
    project = make_project(service)
    behavior = add_behavior(service, project)
    case = add_case(service, project, behavior.id)
    version_id = service.store.list_versions(case.id)[0].id
    fake = FakeValidationService()
    assistant = make_assistant(
        service,
        ScriptedModel(
            [
                plan_tool(
                    "validate_candidate",
                    {"case_id": case.id, "version_id": version_id, "mode": "red"},
                ),
                {"action": "finish", "reason": "cancelled"},
                json.loads(json.dumps(PROPOSAL)),
            ]
        ),
    )
    assistant.validation_service = fake
    task = assistant.prepare_task(
        project_id=project.id,
        behavior_id=behavior.id,
        revision_id=project.defect_revision_id,
        target_case_id=case.id,
        validation_authorized=True,
    )
    original_mark = service.store.mark_assistant_validation_started

    def mark_then_cancel(task_id: str, *, step: int, run_id: str):
        assistant.cancel_task(task_id)
        return original_mark(task_id, step=step, run_id=run_id)

    monkeypatch.setattr(service.store, "mark_assistant_validation_started", mark_then_cancel)
    with pytest.raises(ValidationError, match="取消"):
        assistant.execute_task(task.id)
    assert fake.calls == []
    saved = service.store.get_assistant_task(task.id)
    trace = json.loads(saved.trace_json)
    assert any(item.get("type") == "validation" and item.get("status") == "cancelled" for item in trace)


def test_stale_version_is_rejected_before_validation_start(service):
    project = make_project(service)
    behavior = add_behavior(service, project)
    case = add_case(service, project, behavior.id)
    version = service.store.list_versions(case.id)[0]
    fake = FakeValidationService()
    assistant = make_assistant(
        service,
        ScriptedModel(
            [
                plan_tool(
                    "validate_candidate",
                    {"case_id": case.id, "version_id": version.id, "mode": "red"},
                ),
                {"action": "finish", "reason": "stale target rejected"},
                json.loads(json.dumps(PROPOSAL)),
            ]
        ),
    )
    assistant.validation_service = fake
    task = assistant.prepare_task(
        project_id=project.id,
        behavior_id=behavior.id,
        revision_id=project.defect_revision_id,
        target_case_id=case.id,
        validation_authorized=True,
    )
    service.save_version(
        case_id=case.id,
        expected_version=1,
        content=version.content + "# moved\n",
        fixture_content=version.fixture_content,
        repro_steps="pytest",
        note="stale target",
    )
    completed = assistant.execute_task(task.id)
    trace = json.loads(completed.trace_json)
    assert trace[0]["type"] == "tool"
    assert trace[0]["observation"]["status"] == "rejected"
    assert "摘要" in trace[0]["observation"]["reason"] or "变化" in trace[0]["observation"]["reason"]
    assert fake.calls == []


def test_duplicate_validation_mode_does_not_start_twice(service):
    project = make_project(service)
    behavior = add_behavior(service, project)
    case = add_case(service, project, behavior.id)
    version_id = service.store.list_versions(case.id)[0].id
    fake = FakeValidationService()
    model = ScriptedModel(
        [
            plan_tool("validate_candidate", {"case_id": case.id, "version_id": version_id, "mode": "red"}),
            plan_tool("validate_candidate", {"case_id": case.id, "version_id": version_id, "mode": "red"}),
            {"action": "finish", "reason": "duplicate observed"},
            json.loads(json.dumps(PROPOSAL)),
        ]
    )
    assistant = make_assistant(service, model)
    assistant.validation_service = fake
    task = assistant.prepare_task(
        project_id=project.id,
        behavior_id=behavior.id,
        revision_id=project.defect_revision_id,
        target_case_id=case.id,
        validation_authorized=True,
    )
    completed = assistant.execute_task(task.id)
    trace = json.loads(completed.trace_json)
    assert len(fake.calls) == 1
    assert trace[0]["type"] == "validation"
    assert trace[1]["type"] == "tool"
    assert trace[1]["observation"]["status"] == "duplicate"


def test_validation_budget_reservation_is_atomic_across_threads(service):
    project = make_project(service)
    behavior = add_behavior(service, project)
    case = add_case(service, project, behavior.id)
    version = service.store.list_versions(case.id)[0]
    revision = service.store.get_revision(project.defect_revision_id)
    fixed_revision = service.store.get_revision(project.fixed_revision_id)
    assistant = make_assistant(service, ScriptedModel([]))
    task = assistant.prepare_task(
        project_id=project.id,
        behavior_id=behavior.id,
        revision_id=project.defect_revision_id,
        target_case_id=case.id,
        validation_authorized=True,
    )
    claimed, won = service.store.claim_assistant_task(task.id)
    assert won and claimed is not None
    results = []
    barrier = threading.Barrier(3)

    def call(index: int) -> None:
        mode = "red" if index == 0 else "green"
        revision_id = project.defect_revision_id if mode == "red" else project.fixed_revision_id
        revision_digest = revision.digest if mode == "red" else fixed_revision.digest
        barrier.wait(5)
        results.append(
            service.store.authorize_assistant_validation(
                task.id,
                expected_generation=task.config_generation,
                case_id=case.id,
                version_id=version.id,
                case_version=case.current_version,
                test_sha256=version.test_sha256,
                expected_revision_id=revision_id,
                expected_revision_digest=revision_digest,
                mode=mode,
                run_id=f"run-{index}",
                max_runs=1,
            )
        )

    threads = [threading.Thread(target=call, args=(index,)) for index in range(2)]
    for thread in threads:
        thread.start()
    barrier.wait(5)
    for thread in threads:
        thread.join(5)
    assert len(results) == 2
    assert sum(1 for result in results if result.allowed) == 1
    assert any(result.reason == "budget" for result in results)


def test_interruption_after_start_keeps_start_trace_and_terminal_is_idempotent(service):
    project = make_project(service)
    behavior = add_behavior(service, project)
    case = add_case(service, project, behavior.id)
    version_id = service.store.list_versions(case.id)[0].id

    class InterruptingValidation:
        def start_run(self, **kwargs):
            raise KeyboardInterrupt("window closed during validation")

    assistant = make_assistant(
        service,
        ScriptedModel(
            [
                plan_tool(
                    "validate_candidate",
                    {"case_id": case.id, "version_id": version_id, "mode": "red"},
                ),
            ]
        ),
    )
    assistant.validation_service = InterruptingValidation()
    task = assistant.prepare_task(
        project_id=project.id,
        behavior_id=behavior.id,
        revision_id=project.defect_revision_id,
        target_case_id=case.id,
        validation_authorized=True,
    )
    with pytest.raises(KeyboardInterrupt):
        assistant.execute_task(task.id)
    running = service.store.get_assistant_task(task.id)
    trace = json.loads(running.trace_json)
    started = [item for item in trace if item.get("type") == "validation_started"]
    assert len(started) == 1
    run_id = str(started[0]["run_id"])
    assert service.store.recover_interrupted_tasks() == 1
    interrupted = service.store.get_assistant_task(task.id)
    assert interrupted.status == "interrupted"
    observation = {"executed": False, "allowed": True, "status": "interrupted", "run_id": run_id}
    service.store.complete_assistant_validation(
        task.id, step=int(started[0]["step"]), run_id=run_id, observation=observation
    )
    service.store.complete_assistant_validation(
        task.id, step=int(started[0]["step"]), run_id=run_id, observation=observation
    )
    final_trace = json.loads(service.store.get_assistant_task(task.id).trace_json)
    terminal = [item for item in final_trace if item.get("status") == "interrupted"]
    assert len(terminal) == 1
    assert terminal[0]["observation"] == observation


def test_start_rejection_is_terminal_and_budget_is_not_double_counted(service):
    project = make_project(service)
    behavior = add_behavior(service, project)
    case = add_case(service, project, behavior.id)
    version_id = service.store.list_versions(case.id)[0].id

    class RejectingValidation:
        def __init__(self) -> None:
            self.calls = 0

        def start_run(self, **kwargs):
            self.calls += 1
            raise ValidationError("runner preflight rejected")

    rejecting = RejectingValidation()
    assistant = make_assistant(
        service,
        ScriptedModel(
            [
                plan_tool(
                    "validate_candidate",
                    {"case_id": case.id, "version_id": version_id, "mode": "red"},
                ),
                {"action": "finish", "reason": "rejection observed"},
                json.loads(json.dumps(PROPOSAL)),
            ]
        ),
    )
    assistant.validation_service = rejecting
    task = assistant.prepare_task(
        project_id=project.id,
        behavior_id=behavior.id,
        revision_id=project.defect_revision_id,
        target_case_id=case.id,
        validation_authorized=True,
    )
    completed = assistant.execute_task(task.id)
    trace = json.loads(completed.trace_json)
    assert rejecting.calls == 1
    assert trace[0]["type"] == "validation"
    assert trace[0]["observation"]["status"] == "rejected"
    validations = [item for item in trace if item.get("type") == "validation"]
    assert len(validations) == 1
