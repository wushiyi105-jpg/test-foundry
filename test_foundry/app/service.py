from __future__ import annotations

import difflib
import json
import re
import uuid
from dataclasses import asdict, replace
from datetime import datetime, timezone
from typing import Any

from test_foundry.config import Settings
from test_foundry.domain.quality import (
    CASE_DRAFT,
    CASE_VERIFIED,
    RUN_ERROR,
    RUN_PASSED,
    RUN_QUEUED,
    RUN_REPRODUCED,
    ValidationError,
    classify_run,
    parse_junit,
    sha256_text,
    summarize_run,
    validate_fixture,
    validate_python_test,
)
from test_foundry.domain.records import (
    BehaviorNode,
    Project,
    TestCase,
    TestVersion,
    ValidationRun,
)
from test_foundry.ports.services import PytestRunner, SourceImporter
from test_foundry.ports.store import Store


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class FoundryService:
    def __init__(
        self,
        *,
        store: Store,
        importer: SourceImporter,
        runner: PytestRunner,
        settings: Settings,
    ) -> None:
        self.store = store
        self.importer = importer
        self.runner = runner
        self.settings = settings

    def create_project(
        self, *, name: str, summary: str, contract: str, defect_path: str, fixed_path: str
    ) -> Project:
        name = name.strip()
        if len(name) < 2 or len(name) > 100:
            raise ValidationError("项目名需为 2–100 个字符")
        if not summary.strip():
            raise ValidationError("请写清要防止复发的缺陷")
        if not defect_path.strip() or not fixed_path.strip():
            raise ValidationError("缺陷快照与修复快照都必须填写")
        project_id = str(uuid.uuid4())
        defect = self.importer.import_revision(
            project_id=project_id,
            label="defect",
            relative_path=defect_path,
            revision_id=str(uuid.uuid4()),
        )
        fixed = self.importer.import_revision(
            project_id=project_id,
            label="fixed",
            relative_path=fixed_path,
            revision_id=str(uuid.uuid4()),
        )
        if defect.digest == fixed.digest:
            raise ValidationError("缺陷快照与修复快照内容相同，无法形成红绿对照")
        project = Project(
            id=project_id,
            name=name,
            summary=summary.strip(),
            contract=contract.strip(),
            defect_revision_id=defect.id,
            fixed_revision_id=fixed.id,
            created_at=utc_now(),
        )
        return self.store.create_project(project, defect, fixed)

    def add_behavior(
        self,
        *,
        project_id: str,
        title: str,
        kind: str,
        expected: str,
        source_path: str,
        source_line: int,
        priority: str,
        parent_id: str | None = None,
    ) -> BehaviorNode:
        project = self.store.get_project(project_id)
        if project is None:
            raise ValidationError("项目不存在")
        if len(title.strip()) < 2:
            raise ValidationError("行为标题至少 2 个字符")
        if not expected.strip():
            raise ValidationError("请写清预期行为")
        if kind not in {"behavior", "boundary"}:
            raise ValidationError("节点类型必须是 behavior 或 boundary")
        if priority not in {"high", "medium", "low"}:
            raise ValidationError("优先级必须是 high、medium 或 low")
        if source_line < 1:
            raise ValidationError("源码行号从 1 开始")
        if not source_path.strip():
            raise ValidationError("请填写源码文件")
        if parent_id is not None and self.store.get_behavior(parent_id) is None:
            raise ValidationError("父行为节点不存在")
        behavior = BehaviorNode(
            id=str(uuid.uuid4()),
            project_id=project_id,
            parent_id=parent_id,
            title=title.strip(),
            kind=kind,
            expected=expected.strip(),
            source_path=source_path.strip(),
            source_line=source_line,
            priority=priority,
            created_at=utc_now(),
        )
        return self.store.add_behavior(behavior)

    def create_case(
        self,
        *,
        project_id: str,
        behavior_id: str,
        name: str,
        content: str,
        fixture_content: str = "",
        repro_steps: str = "",
        note: str = "手工创建",
    ) -> TestCase:
        project = self.store.get_project(project_id)
        behavior = self.store.get_behavior(behavior_id)
        if project is None or behavior is None or behavior.project_id != project_id:
            raise ValidationError("项目或行为节点不存在")
        content = validate_python_test(content, max_bytes=self.settings.max_test_bytes)
        fixture_content = validate_fixture(fixture_content)
        stamp = utc_now()
        case_id = str(uuid.uuid4())
        version = TestVersion(
            id=str(uuid.uuid4()),
            case_id=case_id,
            version=1,
            content=content,
            fixture_content=fixture_content,
            repro_steps=repro_steps.strip() or "python -m pytest tests -q",
            test_sha256=sha256_text(content),
            source_digest=project.defect_revision_id,
            note=note,
            created_at=stamp,
        )
        case = TestCase(
            id=case_id,
            project_id=project_id,
            behavior_id=behavior_id,
            name=name.strip() or behavior.title,
            current_version=1,
            status=CASE_DRAFT,
            created_at=stamp,
            updated_at=stamp,
        )
        revision = self.store.get_revision(project.defect_revision_id)
        source_digest = revision.digest if revision else project.defect_revision_id
        return self.store.create_case(case, version, source_digest)

    def save_version(
        self,
        *,
        case_id: str,
        expected_version: int,
        content: str,
        fixture_content: str,
        repro_steps: str,
        note: str,
    ) -> TestCase:
        case = self.store.get_case(case_id)
        if case is None:
            raise ValidationError("测试不存在")
        content = validate_python_test(content, max_bytes=self.settings.max_test_bytes)
        fixture_content = validate_fixture(fixture_content)
        project = self.store.get_project(case.project_id)
        if project is None:
            raise ValidationError("项目不存在")
        revision = self.store.get_revision(project.defect_revision_id)
        stamp = utc_now()
        version = TestVersion(
            id=str(uuid.uuid4()),
            case_id=case.id,
            version=case.current_version + 1,
            content=content,
            fixture_content=fixture_content,
            repro_steps=repro_steps.strip() or "python -m pytest tests -q",
            test_sha256=sha256_text(content),
            source_digest=revision.digest if revision else project.defect_revision_id,
            note=note.strip() or "编辑保存",
            created_at=stamp,
        )
        return self.store.save_version(case.id, expected_version, version)

    def start_run(
        self,
        *,
        project_id: str,
        case_id: str,
        version_id: str,
        revision_id: str,
        mode: str,
        run_key: str,
    ) -> tuple[ValidationRun, bool]:
        if mode not in {"red", "green"}:
            raise ValidationError("验证模式必须是 red 或 green")
        project = self.store.get_project(project_id)
        case = self.store.get_case(case_id)
        version = self.store.get_version(version_id)
        revision = self.store.get_revision(revision_id)
        if project is None or case is None or version is None or revision is None:
            raise ValidationError("项目、测试版本或源码快照不存在")
        if case.project_id != project.id or version.case_id != case.id:
            raise ValidationError("测试版本与项目不匹配")
        if revision.project_id != project.id:
            raise ValidationError("源码快照与项目不匹配")
        expected_revision = (
            project.defect_revision_id if mode == "red" else project.fixed_revision_id
        )
        if revision.id != expected_revision:
            label = "缺陷" if mode == "red" else "修复"
            raise ValidationError(f"{label}验证必须使用对应的{label}快照")
        if not run_key.strip():
            raise ValidationError("缺少幂等运行键")
        run = ValidationRun(
            id=str(uuid.uuid4()),
            project_id=project.id,
            case_id=case.id,
            version_id=version.id,
            revision_id=revision.id,
            mode=mode,
            status=RUN_QUEUED,
            command=self.runner.command,
            exit_code=None,
            duration_ms=0,
            summary="等待执行",
            stdout="",
            stderr="",
            junit_xml="",
            run_key=run_key.strip()[:80],
            created_at=utc_now(),
            finished_at=None,
        )
        created_run, created = self.store.create_run(run)
        if not created:
            return created_run, False
        try:
            result = self.runner.run(
                files=revision.files,
                test_content=version.content,
                fixture_content=version.fixture_content,
                target_name=case.name,
            )
            parsed = parse_junit(result.junit_xml)
            status = classify_run(mode, result.exit_code, parsed)
            summary = summarize_run(status, parsed)
            if result.timed_out:
                status = RUN_ERROR
                summary = f"执行超过 {self.settings.run_timeout_seconds}s，已终止；未生成可信结论。"
            finished = replace(
                run,
                status=status,
                exit_code=result.exit_code,
                duration_ms=result.duration_ms,
                summary=summary,
                stdout=result.stdout,
                stderr=result.stderr,
                junit_xml=result.junit_xml,
                finished_at=utc_now(),
                cases=parsed.cases,
            )
        except Exception as exc:
            finished = replace(
                run,
                status=RUN_ERROR,
                exit_code=None,
                duration_ms=0,
                summary=f"验证执行失败：{type(exc).__name__}",
                stderr=str(exc)[:4000],
                finished_at=utc_now(),
            )
        saved = self.store.finish_run(finished)
        self._refresh_case_status(case_id)
        return saved, True

    def _refresh_case_status(self, case_id: str) -> None:
        case = self.store.get_case(case_id)
        if case is None:
            return
        versions = self.store.list_versions(case.id)
        if not versions:
            return
        current_version_id = versions[0].id
        runs = self.store.list_runs(case.project_id, case_id)
        related = [run for run in runs if run.version_id == current_version_id]
        if any(run.status == RUN_REPRODUCED for run in related) and any(
            run.status == RUN_PASSED for run in related
        ):
            self.store.set_case_status(case_id, CASE_VERIFIED)

    def compare_versions(self, case_id: str, left: int, right: int) -> dict[str, Any]:
        versions = {item.version: item for item in self.store.list_versions(case_id)}
        if left not in versions or right not in versions:
            raise ValidationError("要比较的测试版本不存在")
        diff = list(
            difflib.unified_diff(
                versions[left].content.splitlines(),
                versions[right].content.splitlines(),
                fromfile=f"v{left}",
                tofile=f"v{right}",
                lineterm="",
            )
        )
        return {"left": versions[left], "right": versions[right], "diff": diff}

    def export_project(self, project_id: str) -> dict[str, Any]:
        project = self.store.get_project(project_id)
        if project is None:
            raise ValidationError("项目不存在")
        revisions = self.store.list_revisions(project_id)
        cases = self.store.list_cases(project_id)
        payload: dict[str, Any] = {
            "format": "test-foundry.project.v1",
            "exported_at": utc_now(),
            "project": asdict(project),
            "revisions": [
                {
                    "id": item.id,
                    "label": item.label,
                    "digest": item.digest,
                    "files": [{"path": file.path, "sha256": file.sha256} for file in item.files],
                }
                for item in revisions
            ],
            "behaviors": [asdict(item) for item in self.store.list_behaviors(project_id)],
            "cases": [],
        }
        for case in cases:
            versions = self.store.list_versions(case.id)
            payload["cases"].append(
                {
                    "case": asdict(case),
                    "versions": [asdict(item) for item in versions],
                    "runs": [
                        {
                            "id": run.id,
                            "version_id": run.version_id,
                            "mode": run.mode,
                            "status": run.status,
                            "summary": run.summary,
                            "created_at": run.created_at,
                        }
                        for run in self.store.list_runs(project_id, case.id)
                    ],
                }
            )
        return payload

    def profile(self) -> dict[str, str]:
        raw = self.store.get_setting("profile")
        if raw:
            try:
                value = json.loads(raw)
                if isinstance(value, dict):
                    return {str(key): str(item) for key, item in value.items()}
            except json.JSONDecodeError:
                pass
        return {
            "name": "Dazhao",
            "handle": "@wushiyi105-jpg",
            "phone": "17382987315",
            "bench": "Local bench 01",
        }

    def save_profile(self, values: dict[str, str]) -> None:
        cleaned = {key: value.strip()[:200] for key, value in values.items()}
        self.store.set_setting("profile", json.dumps(cleaned, ensure_ascii=False))

    def general_settings(self) -> dict[str, str]:
        raw = self.store.get_setting("preferences")
        defaults = {"default_mode": "red", "density": "comfortable", "timezone": "Asia/Shanghai"}
        if raw:
            try:
                value = json.loads(raw)
                if isinstance(value, dict):
                    defaults.update({str(key): str(item) for key, item in value.items()})
            except json.JSONDecodeError:
                pass
        return defaults

    def save_general_settings(self, values: dict[str, str]) -> None:
        self.store.set_setting(
            "preferences", json.dumps({key: value.strip()[:80] for key, value in values.items()})
        )


def default_test_template(title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", title.lower()).strip("_")
    if not slug:
        slug = "regression"
    if slug[0].isdigit():
        slug = f"behavior_{slug}"
    return (
        f"def test_{slug}():\n"
        f'    """{title}：先写可失败的目标断言，再在缺陷快照上复现。"""\n'
        '    assert False, "替换为绑定真实源码行为的断言"\n'
    )
