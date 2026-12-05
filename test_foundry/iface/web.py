from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from importlib.resources import files
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from test_foundry import __version__
from test_foundry.adapters.crypto import KeyVault
from test_foundry.adapters.db import Database, SQLAlchemyStore, VersionConflict
from test_foundry.adapters.model_api import ModelError, OpenAICompatibleClient
from test_foundry.adapters.pytest_runner import LocalPytestRunner
from test_foundry.adapters.source_fs import FileSystemSourceImporter
from test_foundry.app.assistant import AssistantService
from test_foundry.app.service import FoundryService, default_test_template
from test_foundry.config import Settings, settings_from_env
from test_foundry.domain.quality import (
    CASE_VERIFIED,
    ValidationError,
    sha256_text,
)
from test_foundry.domain.records import AIConfig
from test_foundry.ports.services import ModelClient

PACKAGE_ROOT = Path(str(files("test_foundry")))
TEMPLATES_DIR = PACKAGE_ROOT / "templates"
STATIC_DIR = PACKAGE_ROOT / "static"


def create_app(
    settings: Settings | None = None,
    model_factory: Callable[[], ModelClient] | None = None,
) -> FastAPI:
    settings = settings or settings_from_env()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    database = Database(settings.database_url)
    database.create_all()
    store = SQLAlchemyStore(database)
    store.recover_interrupted_runs()
    store.recover_interrupted_tasks()
    importer = FileSystemSourceImporter(settings)
    runner = LocalPytestRunner(settings)
    service = FoundryService(store=store, importer=importer, runner=runner, settings=settings)
    vault = KeyVault(settings.data_dir)

    def config_generation() -> str:
        config = store.get_ai_config()
        if config is None:
            return "none"
        raw = "\x1f".join(
            [config.base_url, config.model, config.encrypted_key, config.updated_at]
        )
        return sha256_text(raw)

    def default_model_factory() -> ModelClient:
        config = store.get_ai_config()
        if config is None:
            raise ModelError("尚未配置模型，请先在模型接入页保存 Base URL、模型与 Key", category="config")
        try:
            key = vault.decrypt(config.encrypted_key)
        except ValueError as exc:
            raise ModelError(str(exc), category="config") from exc
        return OpenAICompatibleClient(base_url=config.base_url, model=config.model, api_key=key)

    assistant = AssistantService(
        store=store,
        settings=settings,
        model_factory=model_factory or default_model_factory,
        config_generation=config_generation,
    )

    app = FastAPI(title="Test Foundry", version=__version__, docs_url=None, redoc_url=None)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    app.state.settings = settings
    app.state.store = store
    app.state.service = service
    app.state.assistant = assistant
    app.state.vault = vault

    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    templates.env.filters["status_tone"] = _status_tone
    templates.env.filters["status_label"] = _status_label
    templates.env.filters["shortsha"] = lambda value: str(value)[:10]
    app.state.templates = templates

    def render(request: Request, name: str, **context: object) -> HTMLResponse:
        payload: dict[str, Any] = {
            "request": request,
            "notice": request.query_params.get("notice"),
            "error": request.query_params.get("error"),
            "profile": service.profile(),
        }
        payload.update(context)
        return templates.TemplateResponse(request=request, name=name, context=payload)

    def redirect(path: str, **params: str) -> RedirectResponse:
        query = urlencode({key: value for key, value in params.items() if value})
        if not query:
            return RedirectResponse(path, status_code=303)
        separator = "&" if "?" in path else "?"
        return RedirectResponse(f"{path}{separator}{query}", status_code=303)

    @app.exception_handler(404)
    async def not_found(request: Request, exc: object) -> HTMLResponse:
        return templates.TemplateResponse(
            request=request,
            name="404.html",
            context={"request": request, "profile": service.profile()},
            status_code=404,
        )

    @app.get("/healthz")
    def health() -> JSONResponse:
        return JSONResponse({"status": "ok", "version": __version__})

    @app.get("/", response_class=HTMLResponse)
    def landing(request: Request) -> HTMLResponse:
        projects = _project_cards(store)
        return render(
            request,
            "landing.html",
            projects=projects,
            project_count=len(projects),
            case_count=sum(int(item["cases"]) for item in projects),
            verified_count=sum(int(item["verified"]) for item in projects),
        )

    @app.get("/app", response_class=HTMLResponse)
    def dashboard(request: Request) -> HTMLResponse:
        projects = _project_cards(store)
        queue = _queue(store)
        return render(request, "dashboard.html", projects=projects, queue=queue)

    @app.get("/app/projects/new", response_class=HTMLResponse)
    def new_project(request: Request) -> HTMLResponse:
        return render(
            request,
            "project_new.html",
            import_root=str(settings.import_root),
            examples=_example_paths(settings.import_root),
            form=None,
        )

    @app.post("/app/projects")
    def create_project(
        request: Request,
        name: str = Form(...),
        summary: str = Form(...),
        contract: str = Form(""),
        defect_path: str = Form(...),
        fixed_path: str = Form(...),
    ) -> Response:
        form = {
            "name": name,
            "summary": summary,
            "contract": contract,
            "defect_path": defect_path,
            "fixed_path": fixed_path,
        }
        try:
            project = service.create_project(
                name=name,
                summary=summary,
                contract=contract,
                defect_path=defect_path,
                fixed_path=fixed_path,
            )
        except ValidationError as exc:
            return render(
                request,
                "project_new.html",
                error=str(exc),
                import_root=str(settings.import_root),
                examples=_example_paths(settings.import_root),
                form=form,
            )
        return redirect(f"/app/projects/{project.id}", notice="快照已导入。下一步添加行为节点。")

    @app.get("/app/projects/{project_id}", response_class=HTMLResponse)
    def workspace(
        request: Request,
        project_id: str,
        behavior: str | None = None,
        case: str | None = None,
        version: int | None = None,
    ) -> Response:
        project = store.get_project(project_id)
        if project is None:
            return templates.TemplateResponse(
                request=request,
                name="404.html",
                context={"request": request, "profile": service.profile()},
                status_code=404,
            )
        defect = store.get_revision(project.defect_revision_id)
        fixed = store.get_revision(project.fixed_revision_id)
        if defect is None or fixed is None:
            return redirect("/app", error="项目源码快照缺失，无法打开工作台。")
        behaviors = store.list_behaviors(project_id)
        cases = store.list_cases(project_id)
        selected_case = store.get_case(case) if case else None
        if selected_case is not None and selected_case.project_id != project_id:
            selected_case = None
        selected_behavior = store.get_behavior(behavior) if behavior else None
        if selected_behavior is None and selected_case is not None:
            selected_behavior = store.get_behavior(selected_case.behavior_id)
        if selected_behavior is None and behaviors:
            selected_behavior = behaviors[0]
        if selected_case is None and selected_behavior is not None:
            selected_case = next(
                (item for item in cases if item.behavior_id == selected_behavior.id), None
            )
        versions = store.list_versions(selected_case.id) if selected_case else []
        selected_version = versions[0] if versions else None
        if selected_version is not None and version is not None:
            selected_version = next(
                (item for item in versions if item.version == version), selected_version
            )
        source_excerpt = ""
        if selected_behavior is not None:
            source_excerpt = _source_excerpt(defect.files, selected_behavior.source_path, selected_behavior.source_line)
        runs = store.list_runs(project_id, selected_case.id)[:20] if selected_case else []
        red_run = next(
            (run for run in runs if run.mode == "red" and selected_version and run.version_id == selected_version.id),
            None,
        )
        green_run = next(
            (run for run in runs if run.mode == "green" and selected_version and run.version_id == selected_version.id),
            None,
        )
        return render(
            request,
            "workspace.html",
            project=project,
            defect=defect,
            fixed=fixed,
            revisions=store.list_revisions(project_id),
            behaviors=behaviors,
            cases=cases,
            selected_behavior=selected_behavior,
            selected_case=selected_case,
            selected_version=selected_version,
            versions=versions,
            source_excerpt=source_excerpt,
            runs=runs,
            red_run=red_run,
            green_run=green_run,
            default_content=default_test_template(selected_behavior.title) if selected_behavior else "",
            red_key=str(uuid.uuid4()),
            green_key=str(uuid.uuid4()),
        )

    @app.get("/app/projects/{project_id}/tests/{case_id}")
    def test_detail(project_id: str, case_id: str) -> Response:
        return redirect(f"/app/projects/{project_id}", case=case_id)

    @app.post("/app/projects/{project_id}/behaviors")
    def add_behavior(
        project_id: str,
        title: str = Form(...),
        kind: str = Form(...),
        expected: str = Form(...),
        source_path: str = Form(...),
        source_line: int = Form(...),
        priority: str = Form(...),
        parent_id: str = Form(""),
    ) -> Response:
        try:
            behavior = service.add_behavior(
                project_id=project_id,
                title=title,
                kind=kind,
                expected=expected,
                source_path=source_path,
                source_line=source_line,
                priority=priority,
                parent_id=parent_id or None,
            )
        except ValidationError as exc:
            return redirect(f"/app/projects/{project_id}", error=str(exc))
        return redirect(f"/app/projects/{project_id}", behavior=behavior.id, notice="行为节点已锁定。")

    @app.post("/app/projects/{project_id}/cases")
    def create_case(
        project_id: str,
        behavior_id: str = Form(...),
        name: str = Form(...),
        content: str = Form(...),
    ) -> Response:
        try:
            case = service.create_case(
                project_id=project_id,
                behavior_id=behavior_id,
                name=name,
                content=content,
                fixture_content="",
                repro_steps="python -m pytest tests -q",
                note="手工创建",
            )
        except ValidationError as exc:
            return redirect(f"/app/projects/{project_id}", behavior=behavior_id, error=str(exc))
        return redirect(
            f"/app/projects/{project_id}",
            behavior=behavior_id,
            case=case.id,
            notice="测试草稿 v1 已建立。",
        )

    @app.post("/app/cases/{case_id}/versions")
    def save_version(
        case_id: str,
        expected_version: int = Form(...),
        content: str | None = Form(None),
        fixture_content: str | None = Form(None),
        repro_steps: str | None = Form(None),
        note: str = Form(""),
        behavior_id: str = Form(""),
    ) -> Response:
        case = store.get_case(case_id)
        if case is None:
            return redirect("/app", error="测试不存在。")
        versions = store.list_versions(case_id)
        if not versions:
            return redirect(f"/app/projects/{case.project_id}", error="测试版本不存在。")
        latest = versions[0]
        content = latest.content if content is None else content
        fixture_content = latest.fixture_content if fixture_content is None else fixture_content
        repro_steps = latest.repro_steps if repro_steps is None else repro_steps
        try:
            updated = service.save_version(
                case_id=case_id,
                expected_version=expected_version,
                content=content,
                fixture_content=fixture_content,
                repro_steps=repro_steps,
                note=note or "编辑保存",
            )
        except VersionConflict as exc:
            return redirect(
                f"/app/projects/{case.project_id}",
                case=case_id,
                error=f"{exc}；请刷新后比较版本。",
            )
        except ValidationError as exc:
            return redirect(f"/app/projects/{case.project_id}", case=case_id, error=str(exc))
        return redirect(
            f"/app/projects/{updated.project_id}",
            behavior=updated.behavior_id,
            case=updated.id,
            notice=f"测试 v{updated.current_version} 已保存；旧版本仍保留。",
        )

    @app.post("/app/projects/{project_id}/runs")
    def create_run(
        project_id: str,
        run_key: str = Form(...),
        case_id: str = Form(...),
        version_id: str = Form(...),
        revision_id: str = Form(...),
        mode: str = Form(...),
        expected_test_sha256: str = Form(""),
        expected_revision_digest: str = Form(""),
        expected_case_version: int | None = Form(None),
    ) -> Response:
        try:
            run, _created = service.start_run(
                project_id=project_id,
                case_id=case_id,
                version_id=version_id,
                revision_id=revision_id,
                mode=mode,
                run_key=run_key,
                expected_test_sha256=expected_test_sha256 or None,
                expected_revision_digest=expected_revision_digest or None,
                expected_case_version=expected_case_version,
            )
        except ValidationError as exc:
            return redirect(f"/app/projects/{project_id}", case=case_id, error=str(exc))
        return redirect(f"/app/runs/{run.id}")

    @app.get("/app/runs/{run_id}", response_class=HTMLResponse)
    def run_detail(request: Request, run_id: str) -> Response:
        run = store.get_run(run_id)
        if run is None:
            return templates.TemplateResponse(
                request=request,
                name="404.html",
                context={"request": request, "profile": service.profile()},
                status_code=404,
            )
        project = store.get_project(run.project_id)
        case = store.get_case(run.case_id)
        version = store.get_version(run.version_id)
        revision = store.get_revision(run.revision_id)
        if project is None or case is None or version is None or revision is None:
            return redirect("/app", error="运行记录关联对象缺失。")
        return render(
            request,
            "run_detail.html",
            run=run,
            project=project,
            case=case,
            version=version,
            revision=revision,
            assert_lines="\n".join(
                line for line in version.content.splitlines() if "assert" in line
            ),
        )

    @app.get("/app/projects/{project_id}/history", response_class=HTMLResponse)
    def history(
        request: Request,
        project_id: str,
        case: str | None = None,
        left: int | None = None,
        right: int | None = None,
    ) -> Response:
        project = store.get_project(project_id)
        if project is None:
            return redirect("/app", error="项目不存在。")
        cases = store.list_cases(project_id)
        selected_case = store.get_case(case) if case else (cases[0] if cases else None)
        if selected_case is None:
            return render(request, "history.html", project=project, cases=[], selected_case=None, versions=[], runs=[], diff=None, left=None, right=None)
        versions = store.list_versions(selected_case.id)
        numbers = [item.version for item in versions]
        left_version = left if left in numbers else (numbers[-1] if numbers else None)
        right_version = right if right in numbers else (numbers[0] if numbers else None)
        diff = None
        left_obj = right_obj = None
        if left_version and right_version:
            comparison = service.compare_versions(selected_case.id, left_version, right_version)
            diff = comparison["diff"]
            left_obj = comparison["left"]
            right_obj = comparison["right"]
        return render(
            request,
            "history.html",
            project=project,
            cases=cases,
            selected_case=selected_case,
            versions=versions,
            runs=store.list_runs(project_id, selected_case.id),
            left=left_obj,
            right=right_obj,
            diff=diff,
        )

    @app.get("/app/assistant", response_class=HTMLResponse)
    def assistant_page(
        request: Request,
        project: str | None = None,
        behavior: str | None = None,
        task: str | None = None,
    ) -> HTMLResponse:
        projects = store.list_projects()
        selected_project = store.get_project(project) if project else (projects[0] if projects else None)
        all_behaviors = store.list_behaviors(selected_project.id) if selected_project else []
        all_cases = store.list_cases(selected_project.id) if selected_project else []
        selected_behavior = store.get_behavior(behavior) if behavior else None
        if selected_behavior is None and all_behaviors:
            selected_behavior = all_behaviors[0]
        tasks = store.list_assistant_tasks(selected_project.id) if selected_project else []
        task_obj = store.get_assistant_task(task) if task else None
        if task_obj is not None:
            selected_project = store.get_project(task_obj.project_id)
            all_behaviors = store.list_behaviors(task_obj.project_id)
            all_cases = store.list_cases(task_obj.project_id)
            selected_behavior = store.get_behavior(task_obj.behavior_id)
            tasks = store.list_assistant_tasks(task_obj.project_id)
        proposal = None
        trace = []
        preview_data = None
        applied_case_id = None
        if task_obj is not None:
            preview_data = assistant.preview(task_obj)
            if task_obj.proposal_json and task_obj.proposal_json != "{}":
                proposal = json.loads(task_obj.proposal_json)
            if task_obj.trace_json:
                trace = json.loads(task_obj.trace_json)
            if task_obj.applied_version_id:
                version_obj = store.get_version(task_obj.applied_version_id)
                applied_case_id = version_obj.case_id if version_obj else None
        return render(
            request,
            "assistant.html",
            projects=projects,
            behaviors=all_behaviors,
            cases=all_cases,
            selected_project=selected_project,
            selected_behavior=selected_behavior,
            tasks=tasks,
            task=task_obj,
            preview_data=preview_data,
            proposal=proposal,
            trace=trace,
            applied_case_id=applied_case_id,
        )

    @app.post("/app/assistant/tasks")
    def prepare_assistant(
        project_id: str = Form(...),
        behavior_id: str = Form(...),
        target_case_id: str = Form(""),
    ) -> Response:
        try:
            project = store.get_project(project_id)
            if project is None:
                raise ValidationError("项目不存在。")
            task = assistant.prepare_task(
                project_id=project_id,
                behavior_id=behavior_id,
                revision_id=project.defect_revision_id,
                target_case_id=target_case_id or None,
            )
        except ValidationError as exc:
            return redirect("/app/assistant", project=project_id, behavior=behavior_id, error=str(exc))
        return redirect("/app/assistant", task=task.id)

    @app.post("/app/assistant/{task_id}/run")
    def run_assistant(task_id: str) -> Response:
        try:
            assistant.execute_task(task_id)
        except (ValidationError, ModelError) as exc:
            return redirect("/app/assistant", task=task_id, error=str(exc))
        return redirect("/app/assistant", task=task_id, notice="模型候选已生成，等待你确认应用。")

    @app.post("/app/assistant/{task_id}/cancel")
    def cancel_assistant(task_id: str) -> Response:
        cancelled = assistant.cancel_task(task_id)
        if cancelled:
            return redirect("/app/assistant", task=task_id, notice="任务已取消；后续不会再发送模型请求。")
        return redirect("/app/assistant", task=task_id, error="任务当前不可取消。")

    @app.post("/app/assistant/{task_id}/apply")
    def apply_assistant(task_id: str) -> Response:
        try:
            version_id, action = assistant.apply_task(task_id, service)
        except (ValidationError, VersionConflict) as exc:
            return redirect("/app/assistant", task=task_id, error=str(exc))
        version_obj = store.get_version(version_id)
        if version_obj is None:
            return redirect("/app/assistant", task=task_id, notice="候选已应用。")
        notice = "候选已修订为新的测试版本。" if action == "revise_existing" else "候选已建立为测试草稿 v1。"
        return redirect("/app/assistant", task=task_id, notice=notice)

    @app.get("/app/me", response_class=HTMLResponse)
    def profile_page(request: Request) -> HTMLResponse:
        all_projects = store.list_projects()
        cases = sum(len(store.list_cases(item.id)) for item in all_projects)
        runs = sum(len(store.list_runs(item.id)) for item in all_projects)
        return render(
            request,
            "profile.html",
            counts={"projects": len(all_projects), "cases": cases, "runs": runs},
            database_path=settings.database_url,
        )

    @app.post("/app/me")
    def save_profile(
        name: str = Form(...),
        handle: str = Form(""),
        phone: str = Form(""),
        bench: str = Form(""),
    ) -> Response:
        service.save_profile({"name": name, "handle": handle, "phone": phone, "bench": bench})
        return redirect("/app/me", notice="本机资料已保存。")

    @app.get("/app/settings", response_class=HTMLResponse)
    def settings_page(request: Request) -> HTMLResponse:
        return render(request, "settings.html", settings=service.general_settings())

    @app.post("/app/settings")
    def save_settings(
        default_mode: str = Form(...),
        density: str = Form(...),
        timezone: str = Form(...),
    ) -> Response:
        service.save_general_settings(
            {"default_mode": default_mode, "density": density, "timezone": timezone}
        )
        return redirect("/app/settings", notice="偏好已保存。")

    @app.get("/app/settings/ai", response_class=HTMLResponse)
    def ai_settings(request: Request) -> HTMLResponse:
        config = store.get_ai_config()
        ai = None
        if config is not None:
            try:
                masked = vault.mask(config.encrypted_key)
            except ValueError:
                masked = "无法解密，请重新保存"
            ai = {
                "base_url": config.base_url,
                "model": config.model,
                "masked_key": masked,
                "verified_at": config.verified_at,
                "updated_at": config.updated_at,
            }
        return render(request, "ai_settings.html", ai=ai)

    @app.post("/app/settings/ai")
    def save_ai_config(
        base_url: str = Form(...),
        model: str = Form(...),
        api_key: str = Form(""),
    ) -> Response:
        existing = store.get_ai_config()
        try:
            if not api_key and existing is None:
                raise ValidationError("首次配置必须填写 API Key")
            key = api_key or vault.decrypt(existing.encrypted_key)  # type: ignore[union-attr]
            OpenAICompatibleClient(base_url=base_url, model=model, api_key=key)
        except (ValidationError, ValueError, ModelError) as exc:
            return redirect("/app/settings/ai", error=str(exc))
        encrypted = vault.encrypt(key)
        now = datetime.now(timezone.utc).isoformat()
        store.save_ai_config(
            AIConfig(
                id="default",
                base_url=base_url.rstrip("/"),
                model=model,
                encrypted_key=encrypted,
                verified_at=None,
                updated_at=now,
            )
        )
        return redirect("/app/settings/ai", notice="配置已保存；尚未发送模型请求。")

    @app.post("/app/settings/ai/test")
    def test_ai_config() -> Response:
        config = store.get_ai_config()
        if config is None:
            return redirect("/app/settings/ai", error="尚未保存模型配置。")
        try:
            client = OpenAICompatibleClient(
                base_url=config.base_url,
                model=config.model,
                api_key=vault.decrypt(config.encrypted_key),
            )
            message = client.test_connection()
        except (ModelError, ValueError) as exc:
            return redirect("/app/settings/ai", error=str(exc))
        now = datetime.now(timezone.utc).isoformat()
        store.save_ai_config(
            AIConfig(
                id=config.id,
                base_url=config.base_url,
                model=config.model,
                encrypted_key=config.encrypted_key,
                verified_at=now,
                updated_at=config.updated_at,
            )
        )
        return redirect("/app/settings/ai", notice=message)

    @app.post("/app/settings/ai/delete")
    def delete_ai_config() -> Response:
        store.delete_ai_config()
        return redirect("/app/settings/ai", notice="模型配置与加密 Key 已删除。")

    @app.get("/help", response_class=HTMLResponse)
    def help_page(request: Request) -> HTMLResponse:
        return render(request, "help.html", import_root=str(settings.import_root))

    @app.get("/exports/assistant/{task_id}.json")
    def export_assistant(task_id: str) -> Response:
        task = store.get_assistant_task(task_id)
        if task is None:
            return redirect("/app", error="助手任务不存在。")
        payload = {
            "format": "test-foundry.assistant.v1",
            "id": task.id,
            "project_id": task.project_id,
            "behavior_id": task.behavior_id,
            "revision_id": task.revision_id,
            "status": task.status,
            "request_count": task.request_count,
            "config_generation": task.config_generation,
            "applied_version_id": task.applied_version_id,
            "context": json.loads(task.context_json),
            "trace": json.loads(task.trace_json),
            "proposal": json.loads(task.proposal_json),
        }
        return Response(
            json.dumps(payload, ensure_ascii=False, indent=2),
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="assistant-{task.id[:8]}.json"'},
        )

    @app.get("/exports/projects/{project_id}.json")
    def export_project(project_id: str) -> Response:
        try:
            data = service.export_project(project_id)
        except ValidationError as exc:
            return redirect("/app", error=str(exc))
        content = json.dumps(data, ensure_ascii=False, indent=2)
        return Response(
            content,
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="test-foundry-{project_id[:8]}.json"'},
        )

    @app.get("/exports/runs/{run_id}/junit.xml")
    def export_junit(run_id: str) -> Response:
        run = store.get_run(run_id)
        if run is None or not run.junit_xml:
            return redirect("/app", error="该运行没有可下载的 JUnit。")
        return Response(
            run.junit_xml,
            media_type="application/xml",
            headers={"Content-Disposition": f'attachment; filename="junit-{run.id[:8]}.xml"'},
        )

    @app.get("/exports/cases/{case_id}/test.py")
    def export_test(case_id: str, version: int | None = None) -> Response:
        versions = store.list_versions(case_id)
        if not versions:
            return redirect("/app", error="测试版本不存在。")
        selected = versions[0]
        if version is not None:
            selected = next((item for item in versions if item.version == version), selected)
        return Response(
            selected.content,
            media_type="text/x-python",
            headers={
                "Content-Disposition": f'attachment; filename="test-regression-{case_id[:8]}-v{selected.version}.py"'
            },
        )

    @app.get("/exports/cases/{case_id}/conftest.py")
    def export_fixture(case_id: str, version: int | None = None) -> Response:
        versions = store.list_versions(case_id)
        if not versions:
            return redirect("/app", error="测试版本不存在。")
        selected = versions[0]
        if version is not None:
            selected = next((item for item in versions if item.version == version), selected)
        if not selected.fixture_content:
            return redirect("/app", error="该版本没有 fixture。")
        return Response(
            selected.fixture_content,
            media_type="text/x-python",
            headers={
                "Content-Disposition": f'attachment; filename="conftest-{case_id[:8]}-v{selected.version}.py"'
            },
        )

    return app


def _project_cards(store: SQLAlchemyStore) -> list[dict[str, Any]]:
    cards: list[dict[str, Any]] = []
    for project in store.list_projects():
        cases = store.list_cases(project.id)
        runs = store.list_runs(project.id)
        verified = sum(1 for item in cases if item.status == CASE_VERIFIED)
        latest = runs[0] if runs else None
        if not cases:
            status_label, tone = "待建立测试", "draft"
        elif verified == len(cases):
            status_label, tone = "红绿已核", "pass"
        elif latest and latest.status in {"unexpected_pass", "still_failing", "error"}:
            status_label, tone = "需处理", "fail"
        else:
            status_label, tone = "待验证", "warn"
        defect = store.get_revision(project.defect_revision_id)
        fixed = store.get_revision(project.fixed_revision_id)
        cards.append(
            {
                "project": project,
                "cases": len(cases),
                "verified": verified,
                "runs": len(runs),
                "last_run": latest,
                "status_label": status_label,
                "status_tone": tone,
                "defect_digest": defect.digest if defect else "missing",
                "fixed_digest": fixed.digest if fixed else "missing",
            }
        )
    return cards


def _queue(store: SQLAlchemyStore) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    for project in store.list_projects():
        for case in store.list_cases(project.id):
            if case.status != CASE_VERIFIED:
                items.append(
                    {
                        "kind": "TEST / DRAFT" if case.status == "draft" else "TEST / VERIFY",
                        "title": f"{project.name} · {case.name}",
                        "detail": f"v{case.current_version} · {case.status}",
                        "url": f"/app/projects/{project.id}?case={case.id}",
                    }
                )
        for run in store.list_runs(project.id)[:5]:
            if run.status in {"unexpected_pass", "still_failing"}:
                items.append(
                    {
                        "kind": "RUN / EXCEPTION",
                        "title": f"{project.name} · {run.mode.upper()}",
                        "detail": run.summary,
                        "url": f"/app/runs/{run.id}",
                    }
                )
    return items[:8]


def _example_paths(root: Path) -> list[str]:
    if not root.exists():
        return []
    result: list[str] = []
    for child in sorted(root.iterdir()):
        if child.is_dir() and (child / "src").exists():
            result.append(child.relative_to(root).as_posix())
            for sub in sorted(child.iterdir()):
                if sub.is_dir() and (sub / "src").exists():
                    result.append(sub.relative_to(root).as_posix())
    return result[:20]


def _source_excerpt(files: tuple[object, ...], path: str, line: int) -> str:
    for item in files:
        item_path = getattr(item, "path", "")
        if item_path == path:
            lines = getattr(item, "content", "").splitlines()
            first = max(1, line - 8)
            last = min(len(lines), line + 12)
            return "\n".join(
                f"{number:>4} | {lines[number - 1]}" for number in range(first, last + 1)
            )
    return "源码文件中未找到该路径。"


def _status_tone(value: object) -> str:
    status = str(getattr(value, "status", value))
    mapping = {
        "reproduced": "pass",
        "passed": "pass",
        "verified": "pass",
        "failed": "fail",
        "error": "fail",
        "still_failing": "fail",
        "unexpected_pass": "fail",
        "unverified": "warn",
        "stale": "warn",
        "interrupted": "fail",
        "cancelled": "draft",
        "prepared": "warn",
        "queued": "warn",
        "running": "warn",
        "confirmed": "warn",
        "draft": "draft",
        "skipped": "draft",
    }
    return mapping.get(status, "draft")


def _status_label(value: object) -> str:
    status = str(getattr(value, "status", value))
    mapping = {
        "reproduced": "已复现",
        "passed": "通过",
        "verified": "红绿已核",
        "failed": "失败",
        "error": "执行出错",
        "still_failing": "修复后仍失败",
        "unexpected_pass": "意外通过",
        "unverified": "未验证",
        "stale": "版本已更新",
        "interrupted": "已中断",
        "cancelled": "已取消",
        "prepared": "待确认范围",
        "queued": "排队",
        "running": "执行中",
        "draft": "草稿",
        "confirmed": "已确认",
        "skipped": "跳过",
    }
    return mapping.get(status, status)
