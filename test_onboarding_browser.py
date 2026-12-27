"""Optional Playwright smoke test. Never launch Xray, WT, or an Agent."""
import json
import os
import secrets
import threading
import time
from pathlib import Path
from unittest.mock import patch

from test_proxy_manager import ManagerTests, pm


def run():
    from playwright.sync_api import sync_playwright
    tc = ManagerTests()
    tc.setUp()
    m = tc.manager
    root = tc.root
    (root / pm.CONFIG).unlink()
    m.initialize_config()
    project = root / "demo project"
    profile = root / ".codex"
    profile.mkdir()
    (profile / "config.toml").write_text('model_provider="custom"')
    sid = "12345678-1234-4123-9123-123456789abc"
    archive = profile / "sessions/2026/12/27"
    archive.mkdir(parents=True)
    (archive / f"rollout-{sid}.jsonl").write_text(json.dumps(
        {"type": "session_meta", "payload":{"id": sid, "cwd": str(project)}}) + "\n" +
        json.dumps({"type":"event_msg","payload":{"type":"user_message","message":"Review project"}}))
    inventory = {"profiles":[m.agent_environment("codex", str(profile), "")],
                 "installed":{a:True for a in pm.onboarding.COMMANDS},"handoff":{}}
    ready = False
    launches = []
    def apply(payload):
        nonlocal ready
        ready = True
        return {}
    def runtime(**kwargs):
        return dict(ready=ready, pending=False, running=ready, error="", ports=[], pids=[])
    def invoke(msg, *args, **kwargs):
        if msg["operation"] == "start":
            launches.append(msg)
            return {"id": "1"*32, "recordId": msg["recordId"], "file": msg["file"], "started":int(time.time()*1000),
                    "title":"Demo", "agent":msg["agent"], "cwd":msg["restore"]["cwd"], "alias":msg["alias"]}
        return {"sessions":[], "version":0, "updates":[]}
    m.apply = apply
    m.runtime = runtime
    m.terminals.call = invoke
    m.discover_upstreams = lambda: []
    m.test_entry = lambda p: {**{k:dict(ip="192.0.2.4",ok=True,latencyMs=72) for k in ("SOCKS","HTTP")},
                              "location":"美国 加利福尼亚 洛杉矶 · Example"}
    m.active_tasks = lambda: []
    m.session_activity = lambda *a: "free"
    server = pm.LocalServer(("127.0.0.1",0),pm.Handler)
    server.manager=m
    server.token=secrets.token_urlsafe(32)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    try:
        with sync_playwright() as pw, patch.object(pm.onboarding,"discover",return_value=inventory), \
                patch.object(pm.onboarding,"installed",return_value=True):
            browser=pw.chromium.launch(channel="chrome", headless=True)
            errors=[]
            page=browser.new_page(viewport={"width":1340, "height":810}, locale="zh-CN")
            page.set_default_timeout(5500)
            page.on("pageerror",lambda e: errors.append(str(e)))
            origin="http://127.0.0.1:"+str(server.server_port)
            page.route("**/*",lambda r:r.continue_() if r.request.url.startswith(origin+"/") else r.abort())
            def click(selector):
                page.locator(selector).first.click()
                page.wait_for_selector("#guide[aria-busy]", state="detached")
            def snap(name):
                if folder := os.getenv("GUIDE_QA_DIR"):
                    page.locator("#guide").screenshot(path=str(Path(folder)/(name+".png")))
                assert not page.evaluate("document.querySelector('#guide').scrollWidth>document.querySelector('#guide').clientWidth+1")
            page.goto(origin)
            page.wait_for_selector("#guide [data-g=new]")
            page.mouse.click(280,240)
            page.evaluate("document.activeElement.blur()")
            snap("welcome")
            click("#guide [data-g=new]")
            page.fill("#g-line","malformed")
            click("#guide-go")
            assert page.inner_text("#guide-message")
            page.fill("#g-line","192.0.2.4:1080")
            page.fill("#g-note","Demo")
            m.active_tasks=lambda:[{"label":"Synthetic","phase":"working"}]
            click("#guide-go")
            assert not ready and page.inner_text("#guide-message")
            m.active_tasks=lambda:[]
            page.keyboard.press("Escape")
            page.reload()
            page.wait_for_selector("#guide #g-entry")
            snap("network")
            click("#guide-go")
            snap("new")
            click("#guide-go")
            page.fill("#g-cwd",str(project))
            page.wait_for_selector("#guide-go:enabled")
            snap("project")
            click("#guide-go")
            assert launches and launches[-1]["restore"].get("startAgent") and project.exists()
            assert "-IsolateAgentLogin" in launches[-1]["script"]
            record=launches[-1]["recordId"]
            page.evaluate("id=>setupGuide.exportBat(id)",record)
            snap("export")
            page.keyboard.press("Escape")
            assert not list(m.agent_script_dir.glob("PTY-*.bat"))
            page.evaluate("id=>setupGuide.exportBat(id)",record)
            click("#guide-go")
            assert len(list(m.agent_script_dir.glob("PTY-*.bat")))==1
            click("#guide-go")
            page.reload()
            page.wait_for_selector("#term-previous:not(.hidden)",state="attached")
            assert not page.locator("#guide").is_visible()
            click("[data-tab=settings]")
            click("[data-guide=welcome]")
            click("[data-g=existing]")
            click("#guide-go")
            snap("profiles")
            click("#guide-go")
            page.wait_for_selector("#g-query")
            page.fill("#g-query","review")
            m.session_activity=lambda *a:"unknown"
            click("[data-session='"+sid+"']")
            assert page.locator("#guide-go").is_disabled()
            m.session_activity=lambda *a:"free"
            click("[data-g=retry]")
            snap("session")
            click("#guide-go")
            assert launches[-1]["restore"]["launchArgs"]==["resume",sid]
            assert "-NativeAgentLogin" in launches[-1]["script"]
            assert not errors, errors
            page.unroute_all(behavior="wait")
            browser.close()
            print("PASS: first use, invalid node, isolation, cancel/export, reload, register, search and resume")
    except Exception:
        print("errors",errors)
        raise
    finally:
        server.shutdown()
        server.server_close()
        tc.tearDown()
        tc.doCleanups()


if __name__=="__main__":
    run()
