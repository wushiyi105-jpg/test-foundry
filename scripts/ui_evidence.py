from __future__ import annotations

import contextlib
import hashlib
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
from playwright.sync_api import Page, sync_playwright
from synthetic_model import SyntheticModelServer

ROOT = Path(__file__).resolve().parents[1]
ARTIFACTS = ROOT / "artifacts" / "ui-evidence"
API_SECRET = "sk-ui-secret-not-visible"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def wait_http(url: str, timeout: float = 40) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if httpx.get(url, timeout=1).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.25)
    raise RuntimeError(f"service did not start: {url}")


def png_size(path: Path) -> tuple[int, int]:
    data = path.read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return 0, 0
    return struct.unpack(">II", data[16:24])


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def shot(page: Page, name: str) -> dict[str, object]:
    path = ARTIFACTS / name
    page.screenshot(path=str(path), full_page=True)
    width, height = png_size(path)
    return {"name": name, "bytes": path.stat().st_size, "width": width, "height": height, "sha256": sha256(path)}


def audit_layout(page: Page, label: str) -> dict[str, object]:
    value = page.evaluate(
        """() => {
          const doc = document.documentElement;
          const body = document.body;
          return {
            innerWidth: window.innerWidth,
            htmlScrollWidth: doc.scrollWidth,
            bodyScrollWidth: body.scrollWidth,
            clientWidth: doc.clientWidth,
            offenders: [...document.querySelectorAll('body *')]
              .map((el) => {
                const r = el.getBoundingClientRect();
                const style = getComputedStyle(el);
                return {
                  tag: el.tagName,
                  cls: String(el.className || '').slice(0, 80),
                  left: Math.round(r.left),
                  right: Math.round(r.right),
                  width: Math.round(r.width),
                  scrollWidth: el.scrollWidth,
                  clientWidth: el.clientWidth,
                  overflowX: style.overflowX,
                };
              })
              .filter(
                (item) =>
                  item.right > window.innerWidth + 1 ||
                  (item.scrollWidth > item.clientWidth + 1 &&
                    !['auto', 'scroll', 'hidden'].includes(item.overflowX)),
              )
              .sort((a, b) => b.right - a.right)
              .slice(0, 8),
          };
        }"""
    )
    overflow = max(int(value["htmlScrollWidth"]), int(value["bodyScrollWidth"])) > int(
        value["innerWidth"]
    ) + 1
    assert not overflow, (label, value)
    return {"label": label, "overflow": False, **value}


def accessibility_probe(page: Page, base: str) -> dict[str, object]:
    page.goto(base, wait_until="networkidle")
    page.keyboard.press("Tab")
    first = page.evaluate(
        """() => {
          const el = document.activeElement;
          const style = el ? getComputedStyle(el) : null;
          return {
            tag: el ? el.tagName : "",
            className: el ? String(el.className) : "",
            text: el ? (el.textContent || "").trim().slice(0, 80) : "",
            href: el && el.getAttribute ? el.getAttribute("href") : "",
            outlineStyle: style ? style.outlineStyle : "",
            outlineWidth: style ? style.outlineWidth : "",
            boxShadow: style ? style.boxShadow : "",
          };
        }"""
    )
    assert first["tag"] == "A", first
    assert "skip-link" in str(first["className"]), first
    assert first["href"] == "#main", first
    assert first["outlineStyle"] != "none" and first["outlineWidth"] != "0px", first
    page.keyboard.press("Enter")
    assert page.url.endswith("#main"), page.url
    page.goto(base, wait_until="networkidle")
    page.keyboard.press("Tab")
    page.keyboard.press("Tab")
    second = page.evaluate(
        """() => {
          const el = document.activeElement;
          return {tag: el ? el.tagName : "", text: el ? (el.textContent || "").trim().slice(0, 80) : ""};
        }"""
    )
    return {"first_tab": first, "second_tab": second, "skip_target": "#main"}


def write_download(client: httpx.Client, url: str, name: str) -> dict[str, object]:
    response = client.get(url)
    response.raise_for_status()
    path = ARTIFACTS / name
    path.write_bytes(response.content)
    return {"name": name, "bytes": path.stat().st_size, "sha256": sha256(path)}


def main() -> None:
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    model = SyntheticModelServer()
    model.start()
    app_port = free_port()
    base = f"http://127.0.0.1:{app_port}"
    runtime = Path(tempfile.mkdtemp(prefix="tf-ui-runtime-"))
    env = os.environ.copy()
    env.update(
        {
            "TEST_FOUNDRY_DATA_DIR": str(runtime),
            "TEST_FOUNDRY_DATABASE_URL": f"sqlite:///{(runtime / 'ui.db').as_posix()}",
            "TEST_FOUNDRY_IMPORT_ROOT": str(ROOT / "data"),
            "TEST_FOUNDRY_RUN_TIMEOUT": "30",
            "PYTHONPATH": str(ROOT),
        }
    )
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "test_foundry.iface.web:create_app",
            "--factory",
            "--host",
            "127.0.0.1",
            "--port",
            str(app_port),
        ],
        cwd=ROOT,
        env=env,
        stdout=(ARTIFACTS / "uvicorn.log").open("w", encoding="utf-8"),
        stderr=subprocess.STDOUT,
    )
    screenshots: list[dict[str, object]] = []
    audits: list[dict[str, object]] = []
    try:
        wait_http(f"{base}/healthz")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.goto(base, wait_until="networkidle")
            screenshots.append(shot(page, "01-landing-1280.png"))

            page.goto(f"{base}/app", wait_until="networkidle")
            screenshots.append(shot(page, "02-dashboard-empty-1280.png"))

            page.goto(f"{base}/app/projects/new", wait_until="networkidle")
            screenshots.append(shot(page, "03-project-new-1280.png"))
            page.fill("#name", "会员免运边界")
            page.fill("#summary", "会员在 3000 分应免运，缺陷版仍收 300。")
            page.fill("#contract", "2999 分收 300；3000 分收 0；普通用户从 5000 分免运。")
            page.fill("#defect_path", "demo_project/buggy")
            page.fill("#fixed_path", "demo_project/fixed")
            page.get_by_role("button", name="读取并建立工件").click()
            page.wait_for_url("**/app/projects/*")
            project_url = page.url.split("?")[0]
            project_id = project_url.rstrip("/").rsplit("/", 1)[-1]

            page.locator("summary").filter(has_text="添加行为").click()
            page.fill("#b-title", "会员免运从 3000 分开始")
            page.select_option("#b-kind", "boundary")
            page.fill("#b-expected", "2999 分收 300；3000 分收 0；普通用户仍从 5000 分免运。")
            page.fill("#b-path", "src/demo_shop/shipping.py")
            page.fill("#b-line", "5")
            page.select_option("#b-priority", "high")
            page.get_by_role("button", name="锁定这个预期").click()
            page.wait_for_load_state("networkidle")
            behavior_id = page.url.split("behavior=")[1].split("&")[0]
            workspace_url = f"{base}/app/projects/{project_id}?behavior={behavior_id}"
            page.goto(workspace_url, wait_until="networkidle")
            screenshots.append(shot(page, "04-workspace-empty-1280.png"))

            page.goto(f"{base}/app/settings/ai", wait_until="networkidle")
            page.fill("#base_url", model.url)
            page.fill("#model", "synthetic-model")
            page.fill("#api_key", API_SECRET)
            page.get_by_role("button", name="保存配置", exact=True).click()
            page.wait_for_selector("text=配置已保存")
            screenshots.append(shot(page, "05-ai-settings-saved-1280.png"))
            page.get_by_role("button", name="测试当前配置").click()
            page.wait_for_selector("text=连接成功")
            screenshots.append(shot(page, "06-ai-settings-verified-1280.png"))

            page.goto(
                f"{base}/app/assistant?project={project_id}&behavior={behavior_id}",
                wait_until="networkidle",
            )
            screenshots.append(shot(page, "07-assistant-form-1280.png"))
            page.get_by_role("button", name="查看发送范围").click()
            page.wait_for_selector("text=发送范围确认")
            task_url = page.url
            task_id = task_url.split("task=")[1]
            screenshots.append(shot(page, "08-assistant-scope-1280.png"))
            page.get_by_role("button", name="确认并请求模型").click()
            page.wait_for_selector("text=判断、解释与候选测试", timeout=60000)
            screenshots.append(shot(page, "09-assistant-proposal-1280.png"))
            page.get_by_role("button", name="应用为测试草稿").click()
            page.wait_for_selector("text=已应用")
            screenshots.append(shot(page, "10-assistant-applied-1280.png"))
            link = page.get_by_role("link", name="继续编辑与验证")
            case_url = base + str(link.get_attribute("href"))
            assert case_url
            case_id = case_url.split("case=")[1].split("&")[0]

            page.goto(
                f"{base}/app/assistant?project={project_id}&behavior={behavior_id}",
                wait_until="networkidle",
            )
            page.select_option("#target_case_id", case_id)
            page.check("input[name=validation_authorized]")
            page.get_by_role("button", name="查看发送范围").click()
            page.wait_for_selector("text=执行边界")
            preview_text = page.locator("body").inner_text()
            assert "受控验证（资源限制，不是安全沙箱）" in preview_text, preview_text[-2000:]
            assert "已授权，最多 2 次红/绿运行" in preview_text, preview_text[-2000:]
            assert "测试 SHA-256" in preview_text, preview_text[-2500:]
            assert "红快照" in preview_text and "绿快照" in preview_text, preview_text[-2500:]
            assert "计划摘要" in preview_text, preview_text[-2500:]
            assert "超时" in preview_text and "命令" in preview_text, preview_text[-2500:]
            assert "不是文件系统沙箱" in preview_text, preview_text[-2500:]
            assert "不隔离网络" in preview_text, preview_text[-2500:]
            assert "只运行你信任的代码" in preview_text, preview_text[-2500:]
            assert "受控 runner 不访问模型或外网" not in preview_text, preview_text[-2500:]
            screenshots.append(shot(page, "29-assistant-validation-scope-1280.png"))
            validation_task_id = page.url.split("task=")[1]
            prepared = httpx.get(f"{base}/exports/assistant/{validation_task_id}.json", timeout=10).json()
            assert prepared["context"]["validation_authorized"] is True, prepared["context"]
            target_context = prepared["context"].get("target_case") or {}
            assert target_context.get("version_id"), prepared["context"]
            page.get_by_role("button", name="确认并请求模型").click()
            page.wait_for_selector("text=04 / Tool plan trace", timeout=120000)
            screenshots.append(shot(page, "28-assistant-validation-1280.png"))
            body_text = page.locator("body").inner_text()
            assert "validate_candidate" in body_text, body_text[-2500:]
            page.goto(case_url, wait_until="networkidle")
            editor = page.locator("textarea[name=content]").first
            editor.fill(editor.input_value() + "\n# operator review: boundary checked\n")
            page.locator(".tab-panel.active button[type=submit]").first.click()
            page.wait_for_selector("text=v2")
            audits.append(audit_layout(page, "workspace-1280"))
            screenshots.append(shot(page, "11-workspace-v2-1280.png"))
            workspace_with_case = page.url

            page.get_by_role("button", name="确认对象并运行红测").click()
            page.wait_for_url("**/app/runs/*")
            red_url = page.url
            red_id = red_url.rstrip("/").rsplit("/", 1)[-1]
            assert "REPRODUCED" in page.locator("body").inner_text()
            screenshots.append(shot(page, "12-red-run-1280.png"))

            page.goto(workspace_with_case, wait_until="networkidle")
            page.get_by_role("button", name="确认对象并运行绿测").click()
            page.wait_for_url("**/app/runs/*")
            green_id = page.url.rstrip("/").rsplit("/", 1)[-1]
            assert "PASSED" in page.locator("body").inner_text()
            screenshots.append(shot(page, "13-green-run-1280.png"))

            page.goto(f"{base}/app/projects/{project_id}/history?case={case_id}", wait_until="networkidle")
            screenshots.append(shot(page, "14-history-1280.png"))

            page.goto(f"{base}/app", wait_until="networkidle")
            screenshots.append(shot(page, "15-dashboard-filled-1280.png"))

            page.goto(f"{base}/app/me", wait_until="networkidle")
            screenshots.append(shot(page, "16-profile-1280.png"))

            page.goto(f"{base}/help", wait_until="networkidle")
            screenshots.append(shot(page, "17-help-1280.png"))

            page.goto(f"{base}/app/runs/not-found", wait_until="networkidle")
            screenshots.append(shot(page, "18-not-found-1280.png"))

            page.set_viewport_size({"width": 768, "height": 1000})
            page.goto(workspace_with_case, wait_until="networkidle")
            audits.append(audit_layout(page, "workspace-768"))
            screenshots.append(shot(page, "19-workspace-768.png"))

            mobile390 = browser.new_context(
                viewport={"width": 390, "height": 844},
                screen={"width": 390, "height": 844},
                is_mobile=True,
                has_touch=True,
                device_scale_factor=1,
            )
            page390 = mobile390.new_page()
            page390.goto(workspace_with_case, wait_until="networkidle")
            audits.append(audit_layout(page390, "workspace-390"))
            screenshots.append(shot(page390, "20-workspace-390.png"))
            page390.goto(red_url, wait_until="networkidle")
            screenshots.append(shot(page390, "22-red-run-390.png"))
            page390.goto(f"{base}/app/settings", wait_until="networkidle")
            screenshots.append(shot(page390, "23-settings-390.png"))
            page390.goto(base, wait_until="networkidle")
            screenshots.append(shot(page390, "24-landing-390.png"))

            mobile360 = browser.new_context(
                viewport={"width": 360, "height": 800},
                screen={"width": 360, "height": 800},
                is_mobile=True,
                has_touch=True,
                device_scale_factor=1,
            )
            page360 = mobile360.new_page()
            page360.goto(workspace_with_case, wait_until="networkidle")
            audits.append(audit_layout(page360, "workspace-360"))
            screenshots.append(shot(page360, "25-workspace-360.png"))
            page360.goto(f"{base}/app/settings", wait_until="networkidle")
            audits.append(audit_layout(page360, "settings-360"))
            screenshots.append(shot(page360, "26-settings-360.png"))
            page360.goto(red_url, wait_until="networkidle")
            audits.append(audit_layout(page360, "red-run-360"))
            screenshots.append(shot(page360, "27-red-run-360.png"))
            mobile390.close()
            mobile360.close()

            page.goto(f"{base}/app/settings/ai", wait_until="networkidle")
            api_key_visible = API_SECRET in page.content()
            accessibility = accessibility_probe(page, base)
            browser.close()

        client = httpx.Client(base_url=base, timeout=30)
        for item in screenshots:
            name = str(item["name"])
            expected = 1280
            if "-768." in name:
                expected = 768
            elif "-390." in name:
                expected = 390
            elif "-360." in name:
                expected = 360
            assert item["width"] == expected, (name, item["width"], expected)
        project_export = client.get(f"/exports/projects/{project_id}.json").json()
        assistant_export = client.get(f"/exports/assistant/{task_id}.json").json()
        assistant_validation_export = client.get(
            f"/exports/assistant/{validation_task_id}.json"
        ).json()
        red_junit = write_download(client, f"/exports/runs/{red_id}/junit.xml", "junit-red.xml")
        green_junit = write_download(client, f"/exports/runs/{green_id}/junit.xml", "junit-green.xml")
        validation_trace = [
            item for item in assistant_validation_export["trace"] if item.get("type") == "validation"
        ]
        assert len(validation_trace) == 2, assistant_validation_export["trace"]
        validation_runs = {
            item["observation"]["mode"]: item["observation"] for item in validation_trace
        }
        validation_junits = {
            mode: write_download(
                client,
                f"/exports/runs/{observation['run_id']}/junit.xml",
                f"junit-assistant-{mode}.xml",
            )
            for mode, observation in validation_runs.items()
        }
        test_file = write_download(client, f"/exports/cases/{case_id}/test.py?version=2", "test-regression-v2.py")
        fixture_file = write_download(client, f"/exports/cases/{case_id}/conftest.py?version=2", "conftest-v2.py")
        (ARTIFACTS / "project-export.json").write_text(
            json.dumps(project_export, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (ARTIFACTS / "assistant-task.json").write_text(
            json.dumps(assistant_export, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (ARTIFACTS / "assistant-validation-task.json").write_text(
            json.dumps(assistant_validation_export, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        runs: dict[str, dict[str, object]] = {}
        for run in project_export["cases"][0]["runs"]:
            runs.setdefault(str(run["mode"]), run)
        assert runs["red"]["status"] == "reproduced", runs
        assert runs["green"]["status"] == "passed", runs
        assert runs["red"]["version_id"] == runs["green"]["version_id"]
        assert runs["red"]["target_nodeids"] == ["test_member_shipping_boundary"]
        assert runs["green"]["target_nodeids"] == runs["red"]["target_nodeids"]
        trace = assistant_export["trace"]
        assert [item.get("tool") for item in trace if item.get("type") == "tool"] == [
            "read_behavior",
            "search_existing_tests",
        ]
        assert assistant_export["request_count"] == 4
        assert [item["observation"]["status"] for item in validation_trace] == [
            "reproduced",
            "passed",
        ]
        assert [item["observation"]["mode"] for item in validation_trace] == ["red", "green"]
        assert assistant_validation_export["request_count"] == 4

        from test_foundry.adapters.model_api import ModelError, OpenAICompatibleClient

        with contextlib.suppress(ModelError):
            OpenAICompatibleClient(
                base_url=f"{model.url}/redirect", model="probe", api_key="probe-key"
            ).complete_json(messages=[], schema_name="redirect_probe")
        model_metrics = httpx.get(f"{model.url}/metrics", timeout=5).json()

        summary = {
            "format": "test-foundry.ui-evidence.v1",
            "version": "0.1.7",
            "head": os.environ.get("GITHUB_SHA", "local"),
            "browser_engines": ["chromium"],
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "project_id": project_id,
            "case_id": case_id,
            "task_id": task_id,
            "validation_task_id": validation_task_id,
            "run_ids": {"red": red_id, "green": green_id},
            "validation": {
                "run_ids": {
                    mode: observation["run_id"]
                    for mode, observation in validation_runs.items()
                },
                "statuses": {
                    mode: observation["status"]
                    for mode, observation in validation_runs.items()
                },
                "request_count": assistant_validation_export["request_count"],
                "trace_types": [item.get("type") for item in assistant_validation_export["trace"]],
                "junits": validation_junits,
            },
            "model": {
                "base_url": model.url,
                "request_count": len(
                    [
                        item
                        for item in model_metrics["requests"]
                        if item.get("schema") in {"plan_step", "test_proposal", "connection_test"}
                    ]
                ),
                "by_schema": model_metrics["by_schema"],
                "redirect_probe": {
                    "status": "tested",
                    "source_requests": 1,
                    "target_requests": model_metrics["redirect_target_requests"],
                    "authorization_received": model_metrics["redirect_authorization_received"],
                },
            },
            "api_key_visible_in_page": api_key_visible,
            "screenshots": screenshots,
            "downloads": [
                red_junit,
                green_junit,
                test_file,
                fixture_file,
                *validation_junits.values(),
            ],
            "red": runs["red"],
            "green": runs["green"],
            "assistant": {
                "status": assistant_export["status"],
                "request_count": assistant_export["request_count"],
                "trace_tools": [item.get("tool") for item in trace if item.get("type") == "tool"],
            },
            "assistant_validation": {
                "status": assistant_validation_export["status"],
                "request_count": assistant_validation_export["request_count"],
                "trace_types": [item.get("type") for item in assistant_validation_export["trace"]],
                "template": "validate_candidate red -> green -> finish",
            },
            "layout_audits": audits,
            "accessibility": accessibility,
        }
        assert summary["api_key_visible_in_page"] is False
        assert summary["model"]["redirect_probe"]["target_requests"] == 0
        assert summary["model"]["redirect_probe"]["authorization_received"] is False
        (ARTIFACTS / "ui-summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        record = f"""# Test Foundry UI evidence

- version: 0.1.7
- head: {summary["head"]}
- project: {project_id}
- case: {case_id}
- assistant task: {task_id}
- validation task: {validation_task_id}
- red run: {red_id} (`reproduced`)
- green run: {green_id} (`passed`)
- same test version: {runs["red"]["version_id"]} == {runs["green"]["version_id"]}
- validation: {summary["validation"]["statuses"]} via {summary["validation"]["trace_types"]}
- model requests: {summary["model"]["request_count"]} ({summary["model"]["by_schema"]})
- redirect probe: target_requests={summary["model"]["redirect_probe"]["target_requests"]}, authorization_received=false
- API key visible in page: false
- browser: chromium only; 360 Chromium screenshots 25–27
- layout audits: {len(audits)} widths; no horizontal overflow
- keyboard: first tab `{accessibility["first_tab"]["text"]}` -> `{accessibility["skip_target"]}`
- screenshots: {len(screenshots)} (1280/768/390/360)
"""
        (ARTIFACTS / "case-record.md").write_text(record, encoding="utf-8")
        print(
            json.dumps(
                {
                    "project_id": project_id,
                    "case_id": case_id,
                    "red": red_id,
                    "green": green_id,
                    "validation": validation_task_id,
                },
                ensure_ascii=False,
            )
        )
        client.close()
    finally:
        process.terminate()
        try:
            process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            process.kill()
        model.stop()


if __name__ == "__main__":
    main()
