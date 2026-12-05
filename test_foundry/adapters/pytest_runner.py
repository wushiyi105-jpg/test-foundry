from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from test_foundry.config import Settings
from test_foundry.domain.records import SourceFile
from test_foundry.ports.services import ExecutionResult


class LocalPytestRunner:
    """Resource-limited local subprocess. This is not a security sandbox."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.command = "python -m pytest tests -q --maxfail=5"

    def run(
        self,
        *,
        files: tuple[SourceFile, ...],
        test_content: str,
        fixture_content: str,
        target_name: str,
    ) -> ExecutionResult:
        started = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="test-foundry-run-") as raw_dir:
            root = Path(raw_dir)
            for item in files:
                destination = (root / item.path).resolve()
                if root not in destination.parents:
                    continue
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_text(item.content, encoding="utf-8")
            tests_dir = root / "tests"
            tests_dir.mkdir()
            (tests_dir / "test_regression.py").write_text(test_content, encoding="utf-8")
            if fixture_content.strip():
                (tests_dir / "conftest.py").write_text(fixture_content, encoding="utf-8")
            junit_path = root / "junit.xml"
            env = {
                "PATH": os.environ.get("PATH", ""),
                "PYTHONPATH": os.pathsep.join(
                    [str(root), str(root / "src"), os.environ.get("PYTHONPATH", "")]
                ).strip(os.pathsep),
                "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONHASHSEED": "0",
                "LANG": "C.UTF-8",
                "TEMP": str(root),
                "TMP": str(root),
            }
            if "SYSTEMROOT" in os.environ:
                env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
            command = [
                sys.executable,
                "-m",
                "pytest",
                "tests",
                "-q",
                "--maxfail=5",
                "-p",
                "no:cacheprovider",
                f"--junitxml={junit_path}",
            ]
            try:
                completed = subprocess.run(
                    command,
                    cwd=root,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=self.settings.run_timeout_seconds,
                    check=False,
                )
                timed_out = False
                exit_code = completed.returncode
                stdout = completed.stdout
                stderr = completed.stderr
            except subprocess.TimeoutExpired as exc:
                timed_out = True
                exit_code = 124
                stdout = _decode(exc.stdout)
                stderr = _decode(exc.stderr) + f"\n执行超过 {self.settings.run_timeout_seconds}s，已终止。"
            junit_xml = ""
            if junit_path.exists():
                junit_xml = junit_path.read_text(encoding="utf-8", errors="replace")
            duration_ms = int((time.monotonic() - started) * 1000)
            return ExecutionResult(
                exit_code=exit_code,
                duration_ms=duration_ms,
                stdout=_limit(stdout, self.settings.max_output_bytes),
                stderr=_limit(stderr, self.settings.max_output_bytes),
                junit_xml=_limit(junit_xml, self.settings.max_output_bytes),
                timed_out=timed_out,
            )


def _decode(value: bytes | str | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def _limit(value: str, maximum: int) -> str:
    encoded = value.encode("utf-8", errors="replace")
    if len(encoded) <= maximum:
        return value
    return encoded[:maximum].decode("utf-8", errors="ignore") + "\n[输出已截断]"
