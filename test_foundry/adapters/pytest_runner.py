from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from test_foundry.config import Settings
from test_foundry.domain.quality import test_functions
from test_foundry.domain.records import SourceFile
from test_foundry.ports.services import ExecutionResult

READ_CHUNK = 8192
KILL_GRACE_SECONDS = 8


class LocalPytestRunner:
    """Resource-limited local subprocess. This is not a security sandbox."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.command = "python -m pytest tests -q -s --maxfail=5"

    def run(
        self,
        *,
        files: tuple[SourceFile, ...],
        test_content: str,
        fixture_content: str,
        target_name: str,
        target_nodes: tuple[str, ...] = (),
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
            nodes = tuple(item for item in target_nodes if item.strip())
            if not nodes:
                nodes = test_functions(test_content)
            selectors = [f"tests/test_regression.py::{name}" for name in nodes] or ["tests"]
            command = [
                sys.executable,
                "-m",
                "pytest",
                *selectors,
                "-q",
                "-s",
                "--maxfail=5",
                "-p",
                "no:cacheprovider",
                f"--junitxml={junit_path}",
            ]
            process = subprocess.Popen(
                command,
                cwd=root,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=os.name != "nt",
                creationflags=(
                    int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
                    if os.name == "nt"
                    else 0
                ),
            )
            stdout_capture = _Capture(self.settings.max_output_bytes)
            stderr_capture = _Capture(self.settings.max_output_bytes)
            readers = [
                threading.Thread(
                    target=_drain, args=(process.stdout, stdout_capture), daemon=True
                ),
                threading.Thread(
                    target=_drain, args=(process.stderr, stderr_capture), daemon=True
                ),
            ]
            for thread in readers:
                thread.start()
            timed_out = False
            try:
                process.wait(timeout=self.settings.run_timeout_seconds)
            except subprocess.TimeoutExpired:
                timed_out = True
                _kill_tree(process)
                with contextlib.suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=5)
            for thread in readers:
                thread.join(timeout=KILL_GRACE_SECONDS)
            _close_pipes(process)
            if process.returncode is None:
                _kill_tree(process)
                with contextlib.suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=3)
            exit_code = 124 if timed_out else int(process.returncode or 0)
            junit_xml, junit_truncated = _read_limited(
                junit_path, self.settings.max_output_bytes
            )
            duration_ms = int((time.monotonic() - started) * 1000)
            stderr = stderr_capture.text()
            if timed_out:
                stderr = (
                    stderr
                    + f"\n执行超过 {self.settings.run_timeout_seconds}s，已终止进程树。"
                )[: self.settings.max_output_bytes]
            return ExecutionResult(
                exit_code=exit_code,
                duration_ms=duration_ms,
                stdout=stdout_capture.text(),
                stderr=stderr,
                junit_xml=junit_xml,
                timed_out=timed_out,
                stdout_truncated=stdout_capture.truncated,
                stderr_truncated=stderr_capture.truncated,
                junit_truncated=junit_truncated,
            )


class _Capture:
    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.data = bytearray()
        self.truncated = False

    def add(self, chunk: bytes) -> None:
        remaining = self.limit - len(self.data)
        if remaining > 0:
            self.data.extend(chunk[:remaining])
        if len(chunk) > remaining:
            self.truncated = True

    def text(self) -> str:
        value = bytes(self.data).decode("utf-8", errors="replace")
        if self.truncated:
            value += "\n[输出已截断]"
        return value


def _drain(stream: object, capture: _Capture) -> None:
    if stream is None:
        return
    try:
        while True:
            chunk = stream.read(READ_CHUNK)  # type: ignore[attr-defined]
            if not chunk:
                break
            capture.add(chunk)
    except (OSError, ValueError):
        return


def _read_limited(path: Path, limit: int) -> tuple[str, bool]:
    if not path.exists():
        return "", False
    with path.open("rb") as handle:
        raw = handle.read(limit + 1)
    truncated = len(raw) > limit
    if truncated:
        raw = raw[:limit]
        return raw.decode("utf-8", errors="replace") + "\n[输出已截断]", True
    return raw.decode("utf-8", errors="replace"), False


def _kill_tree(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(process.pid)],
                capture_output=True,
                check=False,
                timeout=KILL_GRACE_SECONDS,
            )
        else:
            killpg = getattr(os, "killpg", None)
            getpgid = getattr(os, "getpgid", None)
            sigkill = getattr(signal, "SIGKILL", None)
            if killpg is not None and getpgid is not None and sigkill is not None:
                killpg(getpgid(process.pid), sigkill)
    except (ProcessLookupError, PermissionError, OSError, subprocess.TimeoutExpired):
        with contextlib.suppress(OSError):
            process.kill()


def _close_pipes(process: subprocess.Popen[bytes]) -> None:
    for stream in (process.stdout, process.stderr):
        if stream is not None:
            with contextlib.suppress(OSError):
                stream.close()
