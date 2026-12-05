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
)
from test_foundry.domain.records import AIConfig, AssistantTask, TestCase, TestVersion
from test_foundry.ports.services import ModelClient
from test_foundry.ports.store import Store

ALLOWED_TOOLS = {"read_behavior", "search_existing_tests", "read_source_span", "read_contract"}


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
    ) -> None:
        self.store = store
        self.settings = settings
        self.model_factory = model_factory
        self._legacy_config_generation = config_generation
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
                }
            ),
            "scope_note": "仅发送所选项目、所选行为、缺陷快照文件清单及引用行段；不发送 Key 或未选文件正文。",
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
                observation = self._run_tool(tool, arguments, context)
                trace.append(
                    {
                        "step": step,
                        "type": "tool",
                        "tool": tool,
                        "arguments": arguments,
                        "rationale": str(plan.get("reason", ""))[:500],
                        "observation": observation,
                    }
                )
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
        }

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

    def _run_tool(self, tool: str, arguments: dict[str, Any], context: dict[str, Any]) -> Any:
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
        raise ValidationError("未登记的工具")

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
