from __future__ import annotations

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

PROPOSAL = {
    "judgment": {
        "summary": "会员免运阈值在 3000 分处最可能漏测，缺陷版会把 300 误当成正确收费。",
        "findings": [
            {
                "behavior": "会员在 3000 分应免运",
                "risk": "阈值回归会让会员在 3000 分仍被收 300",
                "priority": "high",
                "refs": ["src/demo_shop/shipping.py:5-9"],
                "uncertain": False,
            }
        ],
        "refs": ["src/demo_shop/shipping.py:5-9"],
    },
    "explanation": {
        "summary": "同一个测试同时检查 2999 的收费与 3000 的免运，能抓住阈值被写回 5000 的回归。",
        "assertion_basis": "shipping_fee(2999, member=True) 必须为 300，shipping_fee(3000, member=True) 必须为 0；缺陷版在第二个断言返回 300。",
        "refs": ["src/demo_shop/shipping.py:5-9"],
    },
    "generated": {
        "test_name": "test_member_shipping_boundary",
        "test_content": (
            "from demo_shop.shipping import shipping_fee\n\n\n"
            "def test_member_shipping_boundary(member_cases):\n"
            "    for total, expected in member_cases:\n"
            "        assert shipping_fee(total, member=True) == expected\n"
        ),
        "fixture_content": (
            "import pytest\n\n\n"
            "@pytest.fixture\n"
            "def member_cases():\n"
            "    return [(2999, 300), (3000, 0), (5000, 0)]\n"
        ),
        "repro_steps": "python -m pytest tests -q",
    },
    "plan": {
        "decision": "draft_new",
        "next_action": "review_edit",
        "refs": ["src/demo_shop/shipping.py:5-9"],
    },
}


class SyntheticModelServer:
    def __init__(self, host: str = "127.0.0.1", port: int = 0) -> None:
        self.requests: list[dict[str, Any]] = []
        self.target_requests = 0
        self.authorization_received = False
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                if self.path.startswith("/redirect/"):
                    outer.requests.append(
                        {
                            "path": self.path,
                            "schema": "redirect_source",
                            "authorization_present": bool(self.headers.get("Authorization")),
                        }
                    )
                    self.send_response(307)
                    self.send_header("Location", "/capture")
                    self.end_headers()
                    return
                if self.path == "/capture":
                    outer.target_requests += 1
                    outer.authorization_received = bool(self.headers.get("Authorization"))
                    self._json({"ok": False})
                    return
                try:
                    body = json.loads(raw.decode("utf-8"))
                except json.JSONDecodeError:
                    self._json({"error": "bad json"}, status=400)
                    return
                schema = str(body.get("metadata", {}).get("schema", "unknown"))
                messages = body.get("messages", [])
                assistant_turns = sum(
                    1 for item in messages if isinstance(item, dict) and item.get("role") == "assistant"
                )
                outer.requests.append(
                    {
                        "path": self.path,
                        "schema": schema,
                        "assistant_turns": assistant_turns,
                        "authorization_present": bool(self.headers.get("Authorization")),
                        "content_chars": len(raw),
                    }
                )
                if schema == "connection_test":
                    self._json({"choices": [{"message": {"content": json.dumps({"ok": True})}}]})
                    return
                if schema == "plan_step":
                    context = _context(messages)
                    target = context.get("target_case") if isinstance(context, dict) else None
                    observation = _last_observation(messages)
                    if (
                        isinstance(context, dict)
                        and context.get("validation_authorized")
                        and isinstance(target, dict)
                        and target.get("version_id")
                    ):
                        if observation is None:
                            payload = {
                                "action": "tool",
                                "tool": "validate_candidate",
                                "arguments": {
                                    "case_id": target["id"],
                                    "version_id": target["version_id"],
                                    "mode": "red",
                                },
                                "reason": "先确认目标测试在缺陷快照上复现",
                            }
                        elif observation.get("mode") == "red" and observation.get("status") == "reproduced":
                            payload = {
                                "action": "tool",
                                "tool": "validate_candidate",
                                "arguments": {
                                    "case_id": target["id"],
                                    "version_id": target["version_id"],
                                    "mode": "green",
                                },
                                "reason": "红灯已复现，继续验证同一测试在修复快照上转绿",
                            }
                        elif observation.get("mode") == "green" and observation.get("status") == "passed":
                            payload = {"action": "finish", "reason": "红绿结果均已读到，证据足够"}
                        elif observation.get("status") in {"still_failing", "unexpected_pass", "error"}:
                            payload = {
                                "action": "tool",
                                "tool": "read_source_span",
                                "arguments": {
                                    "path": "src/demo_shop/shipping.py",
                                    "start": 1,
                                    "end": 10,
                                },
                                "reason": "验证结果异常，补读实现后再决定候选",
                            }
                        else:
                            payload = {"action": "finish", "reason": "受控验证已返回，结束规划"}
                    elif assistant_turns == 0:
                        payload = {
                            "action": "tool",
                            "tool": "read_behavior",
                            "arguments": {},
                            "reason": "先确认行为与预期",
                        }
                    elif assistant_turns == 1:
                        payload = {
                            "action": "tool",
                            "tool": "search_existing_tests",
                            "arguments": {},
                            "reason": "检查是否已有同一断言",
                        }
                    else:
                        payload = {"action": "finish", "reason": "证据足够生成候选"}
                    self._json({"choices": [{"message": {"content": json.dumps(payload)}}]})
                    return
                if schema == "test_proposal":
                    self._json({"choices": [{"message": {"content": json.dumps(PROPOSAL)}}]})
                    return
                self._json({"error": "unknown schema"}, status=400)

            def do_GET(self):  # noqa: N802
                if self.path == "/metrics":
                    self._json(
                        {
                            "requests": outer.requests,
                            "total": len(outer.requests),
                            "by_schema": _counts(outer.requests),
                            "redirect_target_requests": outer.target_requests,
                            "redirect_authorization_received": outer.authorization_received,
                        }
                    )
                elif self.path == "/health":
                    self._json({"status": "ok"})
                else:
                    self.send_response(404)
                    self.end_headers()

            def _json(self, payload: dict[str, Any], status: int = 200) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, fmt, *args):
                return

        self.server = ThreadingHTTPServer((host, port), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}"

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.server.shutdown()
        self.thread.join(timeout=3)
        self.server.server_close()


def _counts(requests: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in requests:
        schema = str(item.get("schema", "unknown"))
        counts[schema] = counts.get(schema, 0) + 1
    return counts


def _context(messages: list[dict[str, Any]]) -> dict[str, Any]:
    for item in messages:
        if not isinstance(item, dict) or item.get("role") != "user":
            continue
        try:
            value = json.loads(str(item.get("content", "")))
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and "validation_authorized" in value:
            return value
    return {}


def _last_observation(messages: list[dict[str, Any]]) -> dict[str, Any]:
    if not messages:
        return {}
    content = str(messages[-1].get("content", ""))
    prefix = "TOOL OBSERVATION\n"
    if not content.startswith(prefix):
        return {}
    try:
        value = json.loads(content[len(prefix) :])
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def main() -> None:
    server = SyntheticModelServer(port=int(os.environ.get("PORT", "0")))
    server.start()
    port_file = os.environ.get("PORT_FILE")
    if port_file:
        Path(port_file).write_text(str(server.server_port), encoding="utf-8")
    print(server.server_port, flush=True)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        server.stop()


if __name__ == "__main__":
    main()
