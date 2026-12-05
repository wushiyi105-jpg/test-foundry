from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Annotated

import typer
import uvicorn

from test_foundry.adapters.db import Database, SQLAlchemyStore
from test_foundry.adapters.pytest_runner import LocalPytestRunner
from test_foundry.adapters.source_fs import FileSystemSourceImporter
from test_foundry.app.service import FoundryService
from test_foundry.config import settings_from_env
from test_foundry.domain.quality import ValidationError
from test_foundry.iface.web import create_app

app = typer.Typer(help="Test Foundry: fixed defect to regression evidence.", no_args_is_help=True)


def _service() -> FoundryService:
    settings = settings_from_env()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    database = Database(settings.database_url)
    database.create_all()
    store = SQLAlchemyStore(database)
    store.recover_interrupted_runs()
    store.recover_interrupted_tasks()
    return FoundryService(
        store=store,
        importer=FileSystemSourceImporter(settings),
        runner=LocalPytestRunner(settings),
        settings=settings,
    )


@app.command()
def serve(
    host: Annotated[str, typer.Option(help="Bind host; keep loopback for the single-user build.")] = "127.0.0.1",
    port: Annotated[int, typer.Option(help="HTTP port.")] = 8000,
    reload: Annotated[bool, typer.Option(help="Reload during development.")] = False,
) -> None:
    """Start the local web bench."""
    uvicorn.run(create_app(), host=host, port=port, reload=reload)


@app.command("add-project")
def add_project(
    name: Annotated[str, typer.Option()],
    summary: Annotated[str, typer.Option()],
    defect: Annotated[str, typer.Option(help="Defect directory relative to import root.")],
    fixed: Annotated[str, typer.Option(help="Fixed directory relative to import root.")],
    contract: Annotated[str, typer.Option()] = "",
) -> None:
    """Import two immutable source snapshots and create a project."""
    service = _service()
    try:
        project = service.create_project(
            name=name, summary=summary, contract=contract, defect_path=defect, fixed_path=fixed
        )
    except ValidationError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    typer.echo(json.dumps({"id": project.id, "defect_revision_id": project.defect_revision_id, "fixed_revision_id": project.fixed_revision_id}, ensure_ascii=False))


@app.command()
def validate(
    project_id: Annotated[str, typer.Option()],
    case_id: Annotated[str, typer.Option()],
    mode: Annotated[str, typer.Option(help="red or green.")],
) -> None:
    """Run the latest test version against the matching immutable snapshot."""
    service = _service()
    project = service.store.get_project(project_id)
    case = service.store.get_case(case_id)
    if project is None or case is None:
        typer.echo("error: project or case not found", err=True)
        raise typer.Exit(code=2)
    versions = service.store.list_versions(case_id)
    if not versions:
        typer.echo("error: no test version", err=True)
        raise typer.Exit(code=2)
    revision_id = project.defect_revision_id if mode == "red" else project.fixed_revision_id
    run, _ = service.start_run(
        project_id=project_id,
        case_id=case_id,
        version_id=versions[0].id,
        revision_id=revision_id,
        mode=mode,
        run_key=str(uuid.uuid4()),
    )
    typer.echo(json.dumps({"run_id": run.id, "status": run.status, "summary": run.summary}, ensure_ascii=False))
    if run.status not in {"reproduced", "passed"}:
        raise typer.Exit(code=1)


@app.command("export-project")
def export_project(
    project_id: Annotated[str, typer.Option()],
    output: Annotated[Path, typer.Option(help="Output JSON file.")],
) -> None:
    """Export the same project result used by the web UI."""
    service = _service()
    payload = service.export_project(project_id)
    output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    typer.echo(str(output.resolve()))


def main() -> None:
    app()


if __name__ == "__main__":
    main()
