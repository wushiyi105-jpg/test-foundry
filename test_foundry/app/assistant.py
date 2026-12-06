from __future__ import annotations

import json
import re
import uuid
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timezone
from importlib.resources import files as resource_files
from typing import Any

from test_foundry.config import Settings
from test_foundry.domain.quality import (
    CASE_DRAFT,
    ValidationError,
    sha256_text,
    validate_fixture,
    validate_python_test,
    validation_plan_digest,
)
from test_foundry.domain.records import (
    AIConfig,
    AssistantTask,
    AssistantValidationAuthorization,
    TestCase,
    TestVersion,
)
from test_foundry.ports.services import ModelClient
from test_foundry.ports.store import Store

ALLOWED_TOOLS = {
    "read_behavior",
    "search_existing_tests",
    "read_source_span",
    "read_contract",
    "validate_candidate",
}


class AssistantCancelled(ValidationError):
    pass


class ConfigChanged(ValidationError):
    pass



def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _prompt(name: str) -> str:
    return resource_files("test_foundry.prompts").joinpath(name).read_text(encoding="utf-8")


def _next_trace_step(trace: list[dict[str, Any]]) -> int:
    steps = [int(item.get("step", 0)) for item in trace if isinstance(item, dict)]
    return (max(steps) if steps else 0) + 1


class AssistantService:
    def __init__(
        self,
        *,
        store: Store,
        settings: Settings,
        model_factory: Callable[[AIConfig | None], ModelClient],
        config_generation: Callable[[], str] | None = None,
        validation_service: Any = None,
    ) -> None:
        self.store = store
        self.settings = settings
        self.model_factory = model_factory
        self._legacy_config_generation = config_generation
        self.validation_service = validation_service
        self.planner_prompt = _prompt("planner_v1.md")
        self.generator_prompt = _prompt("generator_v1.md")

    def _config_snapshot(self) -> tuple[AIConfig | None, str]:
        if self._legacy_config_generation is not None:
            return self.store.get_ai_config(), self._legacy_config_generation()
        return self.store.get_ai_config_snapshot()

    def prepare_task(
        self,
        *,
        project_id: str,
        behavior_id: str,
        revision_id: str,
        target_case_id: str | None = None,
        validation_authorized: bool = False,
    ) -> AssistantTask:
        project = self.store.get_project(project_id)
        behavior = self.store.get_behavior(behavior_id)
        revision = self.store.get_revision(revision_id)
        if project is None or behavior is None or revision is None:
            raise ValidationError("项目、行为或源码快照不存在")
        if behavior.project_id != project_id or revision.project_id != project_id:
            raise ValidationError("行为或源码快照不属于该项目")
        if revision_id != project.defect_revision_id:
            raise ValidationError("助手应读取缺陷快照，以便生成可复现的回归测试")
        target_case = self.store.get_case(target_case_id) if target_case_id else None
        if target_case is not None and target_case.project_id != project_id:
            raise ValidationError("目标测试不属于该项目")
        target_version = None
        if target_case is not None:
            versions = self.store.list_versions(target_case.id)
            target_version = versions[0] if versions else None
        selected = self._selected_source(behavior.source_path, revision.files)
        excerpt = self._numbered_excerpt(selected, behavior.source_line - 4, behavior.source_line + 24)
        context: dict[str, Any] = {
            "project": {
                "id": project.id,
                "name": project.name,
                "summary": project.summary,
                "contract": project.contract,
            },
            "behavior": {
                "id": behavior.id,
                "title": behavior.title,
                "kind": behavior.kind,
                "expected": behavior.expected,
                "source_ref": f"{behavior.source_path}:{behavior.source_line}",
            },
            "revision": {
                "id": revision.id,
                "label": revision.label,
                "digest": revision.digest,
                "files": [{"path": item.path, "sha256": item.sha256} for item in revision.files],
            },
            "source_excerpt": excerpt,
            "target_case": (
                None
                if target_case is None
                else {
                    "id": target_case.id,
                    "name": target_case.name,
                    "base_version": target_case.current_version,
                    "version_id": target_version.id if target_version else None,
                    "test_sha256": target_version.test_sha256 if target_version else None,
                }
            ),
            "scope_note": "仅发送所选项目、所选行为、缺陷快照文件清单及引用行段；不发送 Key 或未选文件正文。",
            "validation_authorized": bool(validation_authorized),
            "validation_plan": self._validation_plan(project, target_case, target_version),
            "validation_scope": (
                "允许助手在本次规划中调用 validate_candidate，对已存在且已应用的目标测试执行红/绿验证；"
                "最多 2 次，只能选择红或绿快照，不能传入 shell、命令、URL 或任意源码。"
                "执行使用普通 pytest 子进程，只受超时、输出上限和进程树清理等资源限制，"
                "不是文件系统或网络安全沙箱；请只运行你信任的代码。"
                if validation_authorized
                else "未授权受控验证；助手只能读行为、契约、源码和已有测试。"
            ),
        }
        task = AssistantTask(
            id=str(uuid.uuid4()),
            project_id=project_id,
            behavior_id=behavior_id,
            revision_id=revision_id,
            status="prepared",
            request_count=0,
            context_json=json.dumps(context, ensure_ascii=False),
            trace_json="[]",
            proposal_json="{}",
            applied_version_id=None,
            created_at=utc_now(),
            config_generation=self._config_snapshot()[1],
        )
        return self.store.create_assistant_task(task)

    def execute_task(self, task_id: str) -> AssistantTask:
        task, claimed = self.store.claim_assistant_task(task_id)
        if task is None:
            raise ValidationError("助手任务不存在")
        if not claimed:
            if task.status in {"completed", "applied"}:
                return task
            raise ValidationError(f"助手任务当前为 {task.status}，不能重复执行")
        context = json.loads(task.context_json)
        messages = [
            {"role": "system", "content": self.planner_prompt},
            {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
        ]
        raw_trace = json.loads(task.trace_json) if task.trace_json else []
        trace: list[dict[str, Any]] = raw_trace if isinstance(raw_trace, list) else []
        request_count = task.request_count
        plan_finished = False
        try:
            for _ in range(1, 4):
                if request_count >= self.settings.max_model_requests:
                    raise ValidationError("模型请求预算已用尽，未生成候选")
                step = _next_trace_step(trace)
                request_count, client = self._begin_request(task, trace)
                task = replace(task, request_count=request_count)
                plan = client.complete_json(messages=messages, schema_name="plan_step")
                current = self.store.get_assistant_task(task.id)
                if current is None or current.status != "running":
                    raise AssistantCancelled(
                        "任务已取消或不再处于运行状态；未执行模型返回的工具"
                    )
                action = str(plan.get("action", ""))
                if action == "finish":
                    trace.append(
                        {
                            "step": step,
                            "type": "finish",
                            "rationale": str(plan.get("reason", ""))[:500],
                        }
                    )
                    plan_finished = True
                    break
                if action != "tool":
                    raise ValidationError("模型规划返回了未知 action")
                tool = str(plan.get("tool", ""))
                arguments = plan.get("arguments", {})
                if tool not in ALLOWED_TOOLS or not isinstance(arguments, dict):
                    raise ValidationError("模型请求了未登记的工具或参数")
                observation = self._run_tool(
                    tool,
                    arguments,
                    context,
                    task_id=task.id,
                    trace=trace,
                    step=step,
                )
                recorded = False
                if isinstance(observation, dict):
                    recorded = bool(observation.pop("_trace_recorded", False))
                if not recorded:
                    entry_type = (
                        "validation"
                        if tool == "validate_candidate"
                        and isinstance(observation, dict)
                        and observation.get("executed") is True
                        else "tool"
                    )
                    trace.append(
                        {
                            "step": step,
                            "type": entry_type,
                            "tool": tool,
                            "arguments": arguments,
                            "rationale": str(plan.get("reason", ""))[:500],
                            "observation": observation,
                        }
                    )
                else:
                    for item in trace:
                        if isinstance(item, dict) and int(item.get("step", 0)) == step:
                            item["rationale"] = str(plan.get("reason", ""))[:500]
                            break
                messages.append({"role": "assistant", "content": json.dumps(plan, ensure_ascii=False)})
                messages.append(
                    {
                        "role": "user",
                        "content": "TOOL OBSERVATION\n"
                        + json.dumps(observation, ensure_ascii=False)[:12000],
                    }
                )
            if not plan_finished:
                raise ValidationError("模型未在工具步数预算内结束规划，未生成候选")
            if request_count >= self.settings.max_model_requests:
                raise ValidationError("模型请求预算已用尽，未生成候选")
            generation_messages = [
                {"role": "system", "content": self.generator_prompt},
                {
                    "role": "user",
                    "content": json.dumps(
                        {"context": context, "tool_trace": trace}, ensure_ascii=False
                    ),
                },
            ]
            request_count, client = self._begin_request(task, trace)
            task = replace(task, request_count=request_count)
            proposal = client.complete_json(
                messages=generation_messages, schema_name="test_proposal"
            )
            current = self.store.get_assistant_task(task.id)
            if current is None or current.status != "running":
                raise AssistantCancelled("任务已取消；候选未保存")
            clean = self._validate_proposal(proposal, context)
            finished = replace(
                task,
                status="completed",
                request_count=request_count,
                trace_json=json.dumps(trace, ensure_ascii=False),
                proposal_json=json.dumps(clean, ensure_ascii=False),
            )
            stored = self.store.finish_assistant_task(finished)
            if stored.status != "completed":
                raise AssistantCancelled("任务在生成完成前已被取消；候选未保存")
            return stored
        except Exception as exc:
            category = getattr(exc, "category", "validation")
            trace.append(
                {
                    "step": _next_trace_step(trace),
                    "type": "error",
                    "category": category,
                    "message": str(exc)[:1000],
                }
            )
            cancelled = isinstance(exc, (AssistantCancelled, ConfigChanged))
            failed = replace(
                task,
                status="cancelled" if cancelled else "error",
                request_count=request_count,
                trace_json=json.dumps(trace, ensure_ascii=False),
            )
            self.store.finish_assistant_task(failed)
            raise

    def _begin_request(
        self, task: AssistantTask, trace: list[dict[str, Any]]
    ) -> tuple[int, ModelClient]:
        """Build the client from a snapshot, then win one atomic send permit.

        The conditional budget increment inside ``authorize_assistant_request``
        is the linearization point with cancel and config changes.  If a new
        config or a cancellation commits before that point, no call is sent; if
        the permit wins, the client was already built from the same generation.
        """
        config, generation = self._config_snapshot()
        client = self.model_factory(config)
        authorization = self.store.authorize_assistant_request(
            task.id,
            expected_generation=generation,
            trace_json=json.dumps(trace, ensure_ascii=False),
            max_requests=self.settings.max_model_requests,
        )
        if not authorization.allowed:
            if authorization.reason == "config_changed":
                raise ConfigChanged(
                    "模型配置已更改或删除；本次请求未发送，任务已停止"
                )
            if authorization.reason == "budget":
                raise ValidationError("模型请求预算已用尽，未发出下一次请求")
            if authorization.reason == "not_found":
                raise ValidationError("助手任务不存在")
            raise AssistantCancelled(
                "任务已取消或不再处于运行状态；未发送下一次模型请求"
            )
        return authorization.request_count, client

    def cancel_task(self, task_id: str) -> bool:
        return self.store.cancel_assistant_task(task_id)

    def apply_task(self, task_id: str, service: Any = None) -> tuple[str, str]:
        task = self.store.get_assistant_task(task_id)
        if task is None:
            raise ValidationError("助手任务不存在")
        if task.applied_version_id:
            return task.applied_version_id, "already_applied"
        if task.status != "completed":
            raise ValidationError("只有已完成的候选可以应用")
        context = json.loads(task.context_json)
        proposal = json.loads(task.proposal_json)
        generated = proposal["generated"]
        target = context.get("target_case")
        content = validate_python_test(
            str(generated["test_content"]), max_bytes=self.settings.max_test_bytes
        )
        fixture = validate_fixture(str(generated.get("fixture_content", "") or ""))
        stamp = utc_now()
        project = self.store.get_project(task.project_id)
        behavior = self.store.get_behavior(task.behavior_id)
        if project is None or behavior is None:
            raise ValidationError("助手任务关联的项目或行为不存在")
        revision = self.store.get_revision(project.defect_revision_id)
        source_digest = revision.digest if revision else project.defect_revision_id
        action = "draft_new"
        expected_version: int | None = None
        if target:
            case = self.store.get_case(str(target["id"]))
            if case is None:
                raise ValidationError("目标测试不存在")
            base_version = int(target["base_version"])
            if case.current_version != base_version:
                raise ValidationError("目标测试已更新，候选基于旧版本；请重新生成")
            expected_version = base_version
            action = "revise_existing"
            version = TestVersion(
                id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"test-foundry:{task.id}:v{base_version + 1}")),
                case_id=case.id,
                version=base_version + 1,
                content=content,
                fixture_content=fixture,
                repro_steps=str(generated.get("repro_steps", "python -m pytest tests -q"))[:2000],
                test_sha256=sha256_text(content),
                source_digest=source_digest,
                note="AI 候选应用",
                created_at=stamp,
            )
        else:
            case = TestCase(
                id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"test-foundry:{task.id}:case")),
                project_id=task.project_id,
                behavior_id=task.behavior_id,
                name=str(generated.get("test_name", "AI 回归测试"))[:160],
                current_version=1,
                status=CASE_DRAFT,
                created_at=stamp,
                updated_at=stamp,
            )
            version = TestVersion(
                id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"test-foundry:{task.id}:v1")),
                case_id=case.id,
                version=1,
                content=content,
                fixture_content=fixture,
                repro_steps=str(generated.get("repro_steps", "python -m pytest tests -q"))[:2000],
                test_sha256=sha256_text(content),
                source_digest=source_digest,
                note="AI 候选应用",
                created_at=stamp,
            )
        stored_case, stored_version = self.store.apply_assistant_task(
            task.id, case, version, expected_version=expected_version
        )
        _ = stored_case
        return stored_version.id, action

    def preview(self, task: AssistantTask) -> dict[str, Any]:
        context = json.loads(task.context_json)
        return {
            "project": context["project"]["name"],
            "behavior": context["behavior"]["title"],
            "revision": context["revision"]["label"],
            "files": [item["path"] for item in context["revision"]["files"]],
            "source_excerpt": context["source_excerpt"],
            "scope_note": context["scope_note"],
            "validation_authorized": bool(context.get("validation_authorized", False)),
            "validation_plan": context.get("validation_plan") or {},
            "validation_scope": context.get("validation_scope", "未授权受控验证。"),
        }

    def _validation_plan(self, project: Any, case: Any, version: Any) -> dict[str, Any] | None:
        if case is None or version is None:
            return None
        red = self.store.get_revision(project.defect_revision_id)
        green = self.store.get_revision(project.fixed_revision_id)
        runner = getattr(self.validation_service, "runner", None) if self.validation_service else None
        command = getattr(runner, "command", "python -m pytest（受控 runner）")
        plan: dict[str, Any] = {
            "case_id": case.id,
            "case_name": case.name,
            "version_id": version.id,
            "version": version.version,
            "test_sha256": version.test_sha256,
            "red_revision_id": project.defect_revision_id,
            "red_revision_digest": red.digest if red else "—",
            "green_revision_id": project.fixed_revision_id,
            "green_revision_digest": green.digest if green else "—",
            "max_runs": self.settings.max_validation_runs,
            "command": str(command)[:500],
            "timeout_seconds": self.settings.run_timeout_seconds,
            "write_scope": (
                "平台为每次验证新建临时工作区，复制选定快照并写入测试/fixture；"
                "普通 pytest 子进程不是文件系统沙箱，测试或被测代码仍可能改写临时目录之外的文件。"
            ),
            "network": (
                "普通 pytest 子进程不隔离网络，测试或被测代码仍可能访问外网；"
                "验证阶段平台自身不发起模型请求。只运行你信任的代码。"
            ),
        }
        plan["plan_digest"] = validation_plan_digest(plan)
        return plan

    def _selected_source(self, path: str, files: tuple[Any, ...]) -> str:
        for item in files:
            if item.path == path:
                return str(item.content)
        raise ValidationError(f"行为引用的源码文件不存在：{path}")

    def _numbered_excerpt(self, content: str, start: int, end: int) -> str:
        lines = content.splitlines()
        first = max(1, start)
        last = min(len(lines), max(first, end))
        return "\n".join(f"{number:>4} | {lines[number - 1]}" for number in range(first, last + 1))

    def _run_tool(
        self,
        tool: str,
        arguments: dict[str, Any],
        context: dict[str, Any],
        *,
        task_id: str,
        trace: list[dict[str, Any]],
        step: int,
    ) -> Any:
        if tool == "read_behavior":
            return context["behavior"]
        if tool == "read_contract":
            return {"contract": context["project"]["contract"]}
        if tool == "search_existing_tests":
            cases = self.store.list_cases(context["project"]["id"])
            return [
                {
                    "id": case.id,
                    "name": case.name,
                    "status": case.status,
                    "current_version": case.current_version,
                }
                for case in cases
            ]
        if tool == "read_source_span":
            path = str(arguments.get("path", ""))
            try:
                start = int(arguments.get("start", 1))
                end = int(arguments.get("end", start + 20))
            except (TypeError, ValueError) as exc:
                raise ValidationError("read_source_span 参数必须是整数行号") from exc
            if end < start or end - start > 120:
                raise ValidationError("源码读取范围无效或超过 120 行")
            revision = self.store.get_revision(context["revision"]["id"])
            if revision is None:
                raise ValidationError("源码快照不存在")
            for item in revision.files:
                if item.path == path:
                    lines = item.content.splitlines()
                    if start < 1 or end > len(lines):
                        raise ValidationError("源码读取范围超出文件")
                    return {
                        "path": path,
                        "start": start,
                        "end": end,
                        "text": "\n".join(
                            f"{number:>4} | {lines[number - 1]}"
                            for number in range(start, end + 1)
                        ),
                    }
            raise ValidationError("模型请求读取未授权文件")
        if tool == "validate_candidate":
            return self._run_validation(
                arguments, context, task_id=task_id, trace=trace, step=step
            )
        raise ValidationError("未登记的工具")

    def _run_validation(
        self,
        arguments: dict[str, Any],
        context: dict[str, Any],
        *,
        task_id: str,
        trace: list[dict[str, Any]],
        step: int,
    ) -> dict[str, Any]:
        """Run one user-authorized, bounded validation of a stored test version.

        The store reserves the budget and binds the persisted confirmation plan
        (test version/digest, both snapshot ids/digests and resource limits) in
        one conditional transaction.  Cancel or a config change before that
        transaction wins means no runner starts.  After the reservation we
        persist the preallocated run id, then call the controlled service;
        terminal state is written back to the same trace entry so a crash still
        leaves a visible start record.  The durable ``validation_started`` marker
        is the cancel/start linearization point: a cancel that commits before it
        prevents the runner; a cancel after it is terminal for the task, but the
        already-started validation is allowed to finish and its result remains
        visible.
        """
        if not context.get("validation_authorized"):
            return {
                "executed": False,
                "allowed": False,
                "status": "denied",
                "reason": "用户未授权受控验证；未运行任何 pytest。",
            }
        target = context.get("target_case")
        if not isinstance(target, dict) or not target.get("id") or not target.get("version_id"):
            return {
                "executed": False,
                "allowed": False,
                "status": "unavailable",
                "reason": "没有已应用的目标测试版本；受控验证只针对任务准备时选中的当前版本。",
            }
        plan = context.get("validation_plan")
        if not isinstance(plan, dict) or not plan:
            return {
                "executed": False,
                "allowed": False,
                "status": "rejected",
                "reason": "任务没有已持久化的确认计划；请重新准备并确认。",
            }
        try:
            plan_version = int(plan["version"])
            plan_max_runs = int(plan["max_runs"])
            plan_timeout = int(plan["timeout_seconds"])
        except (KeyError, TypeError, ValueError):
            return {
                "executed": False,
                "allowed": False,
                "status": "rejected",
                "reason": "确认计划缺少有效的版本或资源限制；请重新准备并确认。",
            }
        plan_required = {
            "case_id",
            "version_id",
            "test_sha256",
            "red_revision_id",
            "red_revision_digest",
            "green_revision_id",
            "green_revision_digest",
            "command",
        }
        if any(not str(plan.get(name, "")).strip() for name in plan_required):
            return {
                "executed": False,
                "allowed": False,
                "status": "rejected",
                "reason": "确认计划字段不完整；请重新准备并确认。",
            }
        if plan.get("plan_digest") and str(plan["plan_digest"]) != validation_plan_digest(plan):
            return {
                "executed": False,
                "allowed": False,
                "status": "rejected",
                "reason": "确认计划摘要不一致；请重新准备并确认。",
            }
        if self.validation_service is None:
            return {
                "executed": False,
                "allowed": False,
                "status": "unavailable",
                "reason": "当前运行未注入验证服务；未运行任何 pytest。",
            }
        case_id = str(arguments.get("case_id", "")).strip()
        version_id = str(arguments.get("version_id", "")).strip()
        mode = str(arguments.get("mode", "")).strip()
        if mode not in {"red", "green"}:
            raise ValidationError("validate_candidate.mode 只能是 red 或 green")
        if (
            case_id != str(plan.get("case_id"))
            or version_id != str(plan.get("version_id"))
            or str(target.get("id")) != case_id
            or str(target.get("version_id")) != version_id
        ):
            return {
                "executed": False,
                "allowed": False,
                "status": "rejected",
                "reason": "执行参数与已确认计划不一致：目标测试版本或计划参数已变化；请重新准备并确认。",
            }
        project = self.store.get_project(str(context["project"]["id"]))
        case = self.store.get_case(str(plan["case_id"]))
        version = self.store.get_version(str(plan["version_id"]))
        red_revision = self.store.get_revision(str(plan["red_revision_id"]))
        green_revision = self.store.get_revision(str(plan["green_revision_id"]))
        if project is None or case is None or version is None:
            return {
                "executed": False,
                "allowed": False,
                "status": "unavailable",
                "reason": "确认计划引用的项目、测试或版本不存在；请重新准备并确认。",
            }
        if red_revision is None or green_revision is None:
            return {
                "executed": False,
                "allowed": False,
                "status": "unavailable",
                "reason": "确认计划引用的红/绿源码快照不存在；请重新准备并确认。",
            }
        if (
            case.project_id != project.id
            or version.case_id != case.id
            or version.version != plan_version
            or case.current_version != plan_version
            or version.test_sha256 != str(plan["test_sha256"])
        ):
            return {
                "executed": False,
                "allowed": False,
                "status": "rejected",
                "reason": "确认后目标测试版本、版本号或测试摘要已变化；请重新准备并确认。",
            }
        if (
            project.defect_revision_id != str(plan["red_revision_id"])
            or project.fixed_revision_id != str(plan["green_revision_id"])
        ):
            return {
                "executed": False,
                "allowed": False,
                "status": "rejected",
                "reason": "确认后项目红/绿快照指针已变化；请重新准备并确认。",
            }
        if (
            red_revision.project_id != project.id
            or green_revision.project_id != project.id
            or red_revision.digest != str(plan["red_revision_digest"])
            or green_revision.digest != str(plan["green_revision_digest"])
        ):
            return {
                "executed": False,
                "allowed": False,
                "status": "rejected",
                "reason": "确认后红/绿快照摘要或归属已变化；请重新准备并确认。",
            }
        runner = getattr(self.validation_service, "runner", None)
        current_command = str(
            getattr(runner, "command", "python -m pytest（受控 runner）")
        )[:500]
        if (
            self.settings.max_validation_runs != plan_max_runs
            or self.settings.run_timeout_seconds != plan_timeout
            or current_command != str(plan["command"])
        ):
            return {
                "executed": False,
                "allowed": False,
                "status": "rejected",
                "reason": "确认后验证预算、超时或执行命令已变化；请重新准备并确认。",
            }
        expected_revision_id = (
            str(plan["red_revision_id"]) if mode == "red" else str(plan["green_revision_id"])
        )
        expected_revision_digest = (
            str(plan["red_revision_digest"])
            if mode == "red"
            else str(plan["green_revision_digest"])
        )
        _, generation = self._config_snapshot()
        run_id = str(uuid.uuid4())
        authorization: AssistantValidationAuthorization = self.store.authorize_assistant_validation(
            task_id,
            expected_generation=generation,
            case_id=case.id,
            version_id=version.id,
            case_version=plan_version,
            test_sha256=str(plan["test_sha256"]),
            expected_revision_id=expected_revision_id,
            expected_revision_digest=expected_revision_digest,
            mode=mode,
            run_id=run_id,
            max_runs=plan_max_runs,
            expected_timeout_seconds=plan_timeout,
            expected_command=str(plan["command"]),
        )
        if not authorization.allowed:
            if authorization.reason == "config_changed":
                raise ConfigChanged("模型配置已更改；受控验证未启动")
            if authorization.reason == "cancelled":
                raise AssistantCancelled("任务已取消；受控验证未启动")
            if authorization.reason == "budget":
                return {
                    "executed": False,
                    "allowed": False,
                    "status": "budget",
                    "reason": f"本次任务最多运行 {self.settings.max_validation_runs} 次受控验证，预算已用尽。",
                }
            if authorization.reason == "duplicate":
                return {
                    "executed": False,
                    "allowed": True,
                    "status": "duplicate",
                    "run_id": authorization.run_id,
                    "reason": "同一目标版本与模式已经启动过；不会重复运行。",
                }
            return {
                "executed": False,
                "allowed": True,
                "status": "rejected",
                "reason": "受控验证的目标版本、摘要或源码快照已变化；请重新确认。",
            }
        # Reflect the reservation immediately so later request trace writes do
        # not lose the budget evidence.
        trace.clear()
        trace.extend(json.loads(authorization.trace_json))

        current = self.store.get_assistant_task(task_id)
        if current is None or current.status != "running":
            observation = {
                "executed": False,
                "allowed": True,
                "status": "cancelled",
                "reason": "取消先于验证启动；未运行 pytest。",
                "run_id": run_id,
            }
            saved = self.store.complete_assistant_validation(
                task_id, step=authorization.step, run_id=run_id, observation=observation
            )
            self._replace_trace_from(trace, saved)
            observation["_trace_recorded"] = True
            return observation

        marked = self.store.mark_assistant_validation_started(
            task_id, step=authorization.step, run_id=run_id
        )
        self._replace_trace_from(trace, marked)
        # This marker is the durable linearization point for cancel vs. start.
        # A cancel committed before it leaves status != running and prevents the
        # runner; a cancel committed after it cannot retract the started run.
        if marked.status != "running":
            observation = {
                "executed": False,
                "allowed": True,
                "status": "cancelled",
                "reason": "取消先于验证启动；未运行 pytest。",
                "run_id": run_id,
            }
            saved = self.store.complete_assistant_validation(
                task_id, step=authorization.step, run_id=run_id, observation=observation
            )
            self._replace_trace_from(trace, saved)
            observation["_trace_recorded"] = True
            return observation

        binding = sha256_text(f"{task_id}:{case.id}:{version.id}")[:24]
        try:
            run, _created = self.validation_service.start_run(
                project_id=project.id,
                case_id=case.id,
                version_id=version.id,
                revision_id=expected_revision_id,
                mode=mode,
                run_key=f"assistant:{binding}:{mode}",
                expected_case_version=plan_version,
                expected_test_sha256=str(plan["test_sha256"]),
                expected_revision_digest=expected_revision_digest,
                confirmed_plan=plan,
                run_id=run_id,
            )
        except ValidationError as exc:
            observation = {
                "executed": False,
                "allowed": True,
                "status": "rejected",
                "reason": str(exc)[:1000],
                "run_id": run_id,
            }
            saved = self.store.complete_assistant_validation(
                task_id, step=authorization.step, run_id=run_id, observation=observation
            )
            self._replace_trace_from(trace, saved)
            observation["_trace_recorded"] = True
            return observation
        except Exception as exc:  # pragma: no cover - defensive execution boundary
            observation = {
                "executed": False,
                "allowed": True,
                "status": "error",
                "reason": f"{type(exc).__name__}: {str(exc)[:800]}",
                "run_id": run_id,
            }
            saved = self.store.complete_assistant_validation(
                task_id, step=authorization.step, run_id=run_id, observation=observation
            )
            self._replace_trace_from(trace, saved)
            observation["_trace_recorded"] = True
            return observation
        observation = {
            "executed": True,
            "allowed": True,
            "run_id": run.id,
            "mode": run.mode,
            "status": run.status,
            "summary": run.summary[:1200],
            "exit_code": run.exit_code,
            "duration_ms": run.duration_ms,
            "target_nodeids": list(run.target_nodeids),
            "timed_out": run.status == "error" and "超过" in run.summary,
            "cases": [
                {
                    "nodeid": item.nodeid[:300],
                    "status": item.status,
                    "message": item.message[:800],
                }
                for item in run.cases[:20]
            ],
            "source": f"validation_run:{run.id}",
        }
        saved = self.store.complete_assistant_validation(
            task_id, step=authorization.step, run_id=run.id, observation=observation
        )
        self._replace_trace_from(trace, saved)
        observation["_trace_recorded"] = True
        return observation

    def _replace_trace_from(self, trace: list[dict[str, Any]], task: AssistantTask) -> None:
        loaded = json.loads(task.trace_json or "[]")
        if isinstance(loaded, list):
            trace.clear()
            trace.extend(loaded)

    def _validate_proposal(self, proposal: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
        required = {"judgment", "explanation", "generated", "plan"}
        if not required.issubset(proposal):
            raise ValidationError("模型候选缺少 judgment/explanation/generated/plan")
        judgment = proposal["judgment"]
        explanation = proposal["explanation"]
        generated = proposal["generated"]
        plan = proposal["plan"]
        if not all(isinstance(item, dict) for item in (judgment, explanation, generated, plan)):
            raise ValidationError("模型候选的四个部分都必须是对象")
        if not str(judgment.get("summary", "")).strip():
            raise ValidationError("判断缺少 summary")
        findings = judgment.get("findings")
        if not isinstance(findings, list) or not findings:
            raise ValidationError("判断至少需要一条 findings")
        revision = self.store.get_revision(context["revision"]["id"])
        if revision is None:
            raise ValidationError("源码快照已不存在")
        self._refs(judgment.get("refs"), revision.files, "judgment.refs")
        for item in findings:
            if not isinstance(item, dict) or not str(item.get("behavior", "")).strip():
                raise ValidationError("判断 finding 缺少行为")
            if item.get("priority") not in {"high", "medium", "low"}:
                raise ValidationError("判断 finding 的 priority 无效")
            self._refs(item.get("refs"), revision.files, "finding.refs")
        if not str(explanation.get("summary", "")).strip():
            raise ValidationError("解释缺少 summary")
        if not str(explanation.get("assertion_basis", "")).strip():
            raise ValidationError("解释缺少 assertion_basis")
        self._refs(explanation.get("refs"), revision.files, "explanation.refs")
        if plan.get("decision") not in {"draft_new", "revise_existing"}:
            raise ValidationError("规划 decision 无效")
        if plan.get("next_action") not in {"review_edit", "confirm_validation"}:
            raise ValidationError("规划 next_action 无效")
        self._refs(plan.get("refs"), revision.files, "plan.refs")
        content = validate_python_test(
            str(generated.get("test_content", "")), max_bytes=self.settings.max_test_bytes
        )
        fixture = validate_fixture(str(generated.get("fixture_content", "") or ""))
        clean = dict(proposal)
        clean["generated"] = {
            "test_name": str(generated.get("test_name", "test_regression"))[:160],
            "test_content": content,
            "fixture_content": fixture,
            "repro_steps": str(generated.get("repro_steps", "python -m pytest tests -q"))[:2000],
        }
        return clean

    def _refs(self, refs: Any, files: tuple[Any, ...], label: str) -> None:
        if not isinstance(refs, list) or not refs:
            raise ValidationError(f"{label} 必须是非空来源数组")
        source = {item.path: item.content for item in files}
        for raw in refs:
            match = re.fullmatch(r"(.+):(\d+)-(\d+)", str(raw))
            if not match:
                raise ValidationError(f"{label} 的来源格式必须是 path:start-end")
            path, start_raw, end_raw = match.groups()
            start, end = int(start_raw), int(end_raw)
            if path not in source:
                raise ValidationError(f"{label} 引用了未授权文件：{path}")
            lines = source[path].splitlines()
            if start < 1 or end < start or end > len(lines):
                raise ValidationError(f"{label} 引用了无效行段：{raw}")
