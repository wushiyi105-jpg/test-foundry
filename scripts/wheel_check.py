from __future__ import annotations

import tempfile
from importlib.resources import files
from pathlib import Path

from test_foundry.config import Settings
from test_foundry.iface.web import create_app

templates = list((files("test_foundry") / "templates").iterdir())
assert len(templates) >= 13, templates
prompts = list((files("test_foundry") / "prompts").iterdir())
assert any(item.name == "planner_v1.md" for item in prompts), prompts
root = Path(tempfile.mkdtemp(prefix="tf-wheel-"))
settings = Settings(
    data_dir=root,
    database_url=f"sqlite:///{(root / 'wheel.db').as_posix()}",
    import_root=root,
)
app = create_app(settings)
assert app.title == "Test Foundry"
print("wheel resources ok")
