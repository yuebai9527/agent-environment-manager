"""Optional browser QA against an ISOLATED temp copy, using an existing CDP browser.

python test_proxy_manager_browser.py --url http://127.0.0.1:18766 --cdp http://127.0.0.1:45763
Requires websocket-client for QA only; the application has no dependencies.
"""
import argparse
import base64
import re
import tomllib
import json
from pathlib import Path
import socket
import tempfile
import time
import urllib.request
import uuid
from urllib.parse import urlsplit


class Browser:
    def __init__(self, endpoint):
        self.endpoint = endpoint
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def get(self, path):
        with self.opener.open(self.endpoint + path, timeout=10) as response:
            return json.load(response)


class CDP:
    def __init__(self, url):
        import websocket
        parts = urlsplit(url)
        direct = socket.create_connection((parts.hostname, parts.port), timeout=15)
        self.ws = websocket.create_connection(url, socket=direct, timeout=45, suppress_origin=True)
        self.serial = 0
        self.errors = []
        self.drag_data = None

    def call(self, method, params=None):
        self.serial += 1
        serial = self.serial
        self.ws.send(json.dumps({"id": serial, "method": method, "params": params or {}}))
        while True:
            result = json.loads(self.ws.recv())
            if result.get("method") == "Runtime.exceptionThrown":
                self.errors.append(result["params"])
            if result.get("method") == "Input.dragIntercepted":
                self.drag_data = result["params"]["data"]
            if result.get("id") == serial:
                if "error" in result:
                    raise RuntimeError(result["error"])
                return result.get("result", {})

    def evaluate(self, expression):
        result = self.call("Runtime.evaluate", {"expression": expression, "awaitPromise": True, "returnByValue": True})
        if "exceptionDetails" in result:
            raise RuntimeError(result["exceptionDetails"])
        return result.get("result", {}).get("value")

    def wait(self, expression, seconds=30):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if self.evaluate(expression):
                return
            time.sleep(.15)
        raise AssertionError(f"Browser condition timed out: {expression}")

    def click(self, selector):
        self.evaluate(f"document.querySelector({json.dumps(selector)}).click()")

    def open_select(self, selector):
        target = f"document.querySelector({json.dumps(selector)})"
        self.evaluate(f"{target}.focus()")
        for phase in ("rawKeyDown", "keyUp"):
            self.call("Input.dispatchKeyEvent", {"type": phase, "key": "ArrowDown", "code": "ArrowDown",
                                                "windowsVirtualKeyCode": 40, "nativeVirtualKeyCode": 40, "modifiers": 1})
        self.wait(f"{target}.matches(':open')")

    def close_select(self, selector):
        self.call("Input.dispatchKeyEvent", {"type": "rawKeyDown", "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27})
        self.wait(f"!document.querySelector({json.dumps(selector)}).matches(':open')")


def verify_project_links(page, version):
    profile = "https://github.com/yuebai9527"
    repo = profile + "/agent-environment-manager"
    links = page.evaluate("""Array.from(document.querySelectorAll('.sidebar-bottom a'), a => ({
      id: a.id, text: a.textContent, href: a.href, visible: !!a.offsetWidth,
      safe: a.protocol === 'mailto:' ? !a.target :
        a.target === '_blank' && a.relList.contains('noopener') && a.relList.contains('noreferrer'),
      hint: a.dataset.tooltip
    }))""")
    assert all(a["visible"] and a["safe"] and a["hint"] for a in links)
    by_id = {a["id"]: a for a in links}
    assert by_id["project-version"]["text"] == version
    assert by_id["project-version"]["href"] == repo + "/releases/tag/" + version
    assert by_id["project-author"]["text"] == "@yuebai9527"
    assert by_id["project-author"]["href"] == profile
    assert by_id["project-contact"]["href"] == repo + "/issues"
    assert by_id["project-contact"]["text"] in ("联系作者", "Contact")
    assert by_id["project-email"]["text"] == "yuebai9527@gmail.com"
    assert by_id["project-email"]["href"] == "mailto:" + by_id["project-email"]["text"]


def verify_taskbar_status(page):
    assert page.evaluate("""(() => {
      const link = document.querySelector('link[rel="icon"]');
      const paint = rows => { taskbarStatus.update(rows); return link.href; };
      const active = {workState:'working'};
      const replied = {workState:'done', unreadReply:true};
      const closed = {...replied, closed:true};
      const attention = {workState:'attention'};
      const unknown = {workState:'unknown'};
      try {
        const idle = paint([]);
        const working = paint([active]);
        const mixed = paint([active, replied]);
        const done = paint([replied]);
        const alert = paint([attention, replied]);
        const check = paint([unknown]);
        taskbarStatus.disconnected();
        const offline = link.href;
        const icons = [working, mixed, done, alert, check, offline];
        const counts = taskbarCounts([active, replied, closed, attention, unknown]);
        return icons.every(href => href.startsWith('data:image/png')) &&
          new Set(icons).size === icons.length && counts.unread === 1 && counts.working === 1 &&
          counts.attention === 1 && counts.unknown === 1 && paint([closed]) === idle &&
          paint([{workState:'done'}]) === done && paint([{unreadReply:true}]) === done &&
          paint([active, attention, replied]) !== alert && paint([active, unknown]) === working &&
          paint(Array(9).fill(replied)) !== paint(Array(10).fill(replied)) &&
          paint(Array(10).fill(replied)) === paint(Array(15).fill(replied));
      } finally { taskbarStatus.update(scriptWindows.rows()); }
    })()""")
    assert page.evaluate("""(async () => {
      const link = document.querySelector('link[rel="icon"]');
      const active = {workState:'working'}, alert = {workState:'attention'}, reply = {workState:'done'};
      const sample = async () => {
        const icons = new Set([link.href]), title = document.title;
        const watch = new MutationObserver(() => icons.add(link.href));
        watch.observe(link, {attributes:true, attributeFilter:['href']});
        await new Promise(resolve => setTimeout(resolve, 1050));
        watch.disconnect();
        return title === document.title ? icons.size : 0;
      };
      try {
        taskbarStatus.update([active, active]);
        if (await sample() < 2) return false;
        taskbarStatus.update([active, alert, reply]);
        if (await sample() < 2) return false;
        taskbarStatus.update([{...active, closed:true}, alert, reply]);
        if (await sample() !== 1) return false;
        taskbarStatus.update([active]);
        taskbarStatus.disconnected();
        return await sample() === 1;
      } finally { taskbarStatus.update(scriptWindows.rows()); }
    })()""")


def verify_message_history(page, root):
    from wt_messages import MessageHistory

    store = MessageHistory(root)
    window = {"id": uuid.uuid4().hex, "alias": "History QA"}
    ids = []
    try:
        for i in range(33):
            mid = store.record(window, f"Question {i}", "sent")
            ids.append(mid)
            store.attach(window["id"], {mid: (uuid.uuid4().hex, "codex", f"QA-reply number {i}",
                                              time.time_ns() // 1_000_000)}, {})
        with store.connection() as db:
            db.execute("UPDATE messages SET created=created-86400000 WHERE window=? AND id<=?",
                       (window["id"], ids[16]))
            db.execute("UPDATE responses SET created=created-86400000 WHERE turn IN "
                       "(SELECT turn FROM response_links JOIN messages ON id=message WHERE window=? AND id<=?)",
                       (window["id"], ids[16]))
        page.evaluate(f"wtHistory.open('{window['id']}')")
        page.wait("document.querySelectorAll('.wt-entry').length === 60")
        assert page.evaluate("!!document.querySelector('#wt-results .wt-markdown')")
        assert page.evaluate("!document.querySelector('#wt-compose').offsetWidth")
        page.click("[data-history=density]")
        page.wait("document.querySelectorAll('.wt-line').length === 60")
        bottom = "(() => {const l=document.querySelector('#wt-results');return l.scrollHeight-l.clientHeight-l.scrollTop<2})()"
        assert page.evaluate(bottom)
        assert page.evaluate("document.querySelectorAll('.wt-day').length === 2")
        assert page.evaluate("document.querySelector('.wt-turn:last-child').textContent.includes('number 32')")
        assert page.evaluate("!document.querySelector('.wt-body, .wt-markdown, #wt-page')")
        assert page.evaluate("""[...document.querySelectorAll('.wt-entry')].every(entry => {
            const row = entry.getBoundingClientRect();
            const line = entry.querySelector('.wt-line').getBoundingClientRect();
            return entry.classList.contains('is-reply') ? line.left === row.left && line.right < row.right :
              line.right === row.right && line.left > row.left;
        })""")
        page.click("[data-history=pin]")
        page.click('[data-tab="agentEnvironments"]')
        assert page.evaluate("document.querySelector('#wt-history').classList.contains('hidden')")
        page.click('[data-tab="nodes"]')
        page.wait("document.querySelectorAll('.wt-line').length === 60")
        page.click(".wt-turn:last-child .wt-entry.is-reply .wt-line")
        page.wait("document.querySelector('.wt-markdown')?.textContent.includes('number 32')")
        page.evaluate("""(() => {
          document.querySelector('#wt-results').scrollTop = 55;
          window.anchorRow = document.querySelector('.wt-turn');
          window.anchorY = anchorRow.getBoundingClientRect().top;
        })()""")
        page.wait("document.querySelectorAll('.wt-line').length === 66")
        assert page.evaluate("anchorRow.isConnected && Math.abs(anchorRow.getBoundingClientRect().top - anchorY)<2")
        assert page.evaluate("document.querySelectorAll('.wt-day').length === 2")
        page.click("[data-history=latest]")
        assert page.evaluate(bottom)
        page.click("[data-history=scope]")
        page.wait("location.hash === '#message-history' && !!document.querySelector('.wt-conversation')")
        page.click("[data-history=analysis]")
        page.wait("!!document.querySelector('#wt-detail .wt-markdown')")
        page.evaluate(f"""(() => {{
            const select = document.querySelector('#wt-window');
            select.value = '{window["id"]}';
            select.dispatchEvent(new Event('change'));
        }})()""")
        page.wait("document.querySelector('#wt-counts b')?.textContent === '33'")
        assert page.evaluate(bottom)
        assert page.evaluate("document.querySelector('.wt-summary:last-child').getAttribute('aria-current') === 'true'")
        page.evaluate("document.querySelector('#wt-results').scrollTop = 0")
        page.wait("document.querySelectorAll('.wt-summary').length === 33")
        assert page.evaluate("document.querySelector('.wt-summary').textContent.includes('Question 0')")
        assert page.evaluate("""(() => {
            const first = document.querySelector('.wt-summary');
            const sent = first.querySelector('.wt-preview-line:not(.is-reply)').getBoundingClientRect();
            const reply = first.querySelector('.wt-preview-line.is-reply').getBoundingClientRect();
            return sent.left > reply.left && sent.right > reply.right;
        })()""")
        assert page.evaluate(f"document.querySelector('#wt-window').value === '{window['id']}'")
        page.evaluate("""(() => {
            const search = document.querySelector('#wt-query');
            search.value = 'QAreply 31';
            search.dispatchEvent(new Event('input'));
        })()""")
        page.wait("document.querySelectorAll('.wt-summary').length === 1 && !!document.querySelector('#wt-detail mark')")
        assert page.evaluate("document.querySelector('#wt-detail').textContent.includes('number 31')")
        page.click('[data-history="reset"]')
        page.click('[data-tab="nodes"]')
        page.click('[data-history="close"]')
        print("PASS collapsed message rows, continuous history, window scope and reply search")
    finally:
        for mid in ids:
            store.change(mid)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--cdp", required=True)
    args = parser.parse_args()
    app = Browser(args.url.rstrip("/"))
    health = app.get("/api/health")
    root = Path(health["root"]).resolve()
    if root.parent != Path(tempfile.gettempdir()).resolve() or not root.name.startswith("proxy-manager-browser-"):
        raise SystemExit("Browser mutation tests require an isolated proxy-manager-browser-* temp directory.")
    before = (root / "chain-new.json").read_bytes()
    browser_http = Browser(args.cdp.rstrip("/"))
    connection = CDP(browser_http.get("/json/version")["webSocketDebuggerUrl"])
    pages = browser_http.get("/json/list")
    target = next((p for p in pages if p.get("type") == "page" and p.get("url", "").startswith(args.url)), None)
    created = target is None
    if created:
        target_id = connection.call("Target.createTarget", {"url": args.url})["targetId"]
        target = next(p for p in browser_http.get("/json/list") if p["id"] == target_id)
    connection.call("Target.activateTarget", {"targetId": target["id"]})
    page = CDP(target["webSocketDebuggerUrl"])
    page.call("Runtime.enable")
    page.call("Page.enable")
    try:
        page.call("Page.addScriptToEvaluateOnNewDocument", {"source": """
          const AgentWindowEvents = window.EventSource;
          window.EventSource = class extends AgentWindowEvents {
            constructor(url) {
              super(url);
              if (url.startsWith('/api/agent-windows?')) window.qaAgentWindowEvents = this;
            }
          };
        """})
        page.call("Emulation.setDeviceMetricsOverride", {"width": 1360, "height": 900, "deviceScaleFactor": 1, "mobile": False})
        page.call("Page.reload", {"ignoreCache": True})
        page.wait("document.querySelector('#node-count')?.textContent === '3' && !document.querySelector('#loading').open")
        assert page.evaluate("document.querySelectorAll('.node-group').length") == 3
        verify_project_links(page, app.get("/api/session")["version"])
        verify_taskbar_status(page)
        verify_message_history(page, root)
        assert page.evaluate("[...document.querySelectorAll('.node-number')].map(number => number.textContent).join(',') === '03,02,01'")
        assert page.evaluate("document.querySelector('.copyable-port code').textContent.startsWith('127.0.0.1:')")
        assert page.evaluate("""(() => {
          const header = document.querySelector('.workspace-header');
          const title = header.querySelector('h1').getBoundingClientRect();
          const browser = header.querySelector('.browser-tools').getBoundingClientRect();
          const actions = header.querySelector('.header-actions').getBoundingClientRect();
          return title.right <= browser.left && browser.right <= actions.left;
        })()""")
        node_order = "[...document.querySelectorAll('.node-group')].map(row => row.dataset.nodeHost)"
        original = page.evaluate(node_order)
        points = page.evaluate("""(() => {
          const rows = [...document.querySelectorAll('.node-group')];
          const handle = rows.at(-1).querySelector('[data-node-order]').getBoundingClientRect();
          const target = rows[0].getBoundingClientRect();
          return {start: {x: handle.x + handle.width / 2, y: handle.y + handle.height / 2},
                  end: {x: handle.x + handle.width / 2, y: target.top + 9}};
        })()""")
        start, end = points["start"], points["end"]
        page.call("Input.setInterceptDrags", {"enabled": True})
        page.call("Input.dispatchMouseEvent", {"type": "mouseMoved", **start})
        page.call("Input.dispatchMouseEvent", {"type": "mousePressed", "button": "left", "buttons": 1, "clickCount": 1, **start})
        page.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "button": "left", "buttons": 1, "x": start["x"], "y": start["y"] - 15})
        page.wait("!!document.querySelector('.node-group.is-dragging')", seconds=4)
        assert page.drag_data is not None
        for phase in ("dragEnter", "dragOver"):
            page.call("Input.dispatchDragEvent", {"type": phase, **end, "data": page.drag_data})
        page.wait("document.querySelector('.node-group').classList.contains('drop-before')", seconds=4)
        page.call("Input.dispatchDragEvent", {"type": "drop", **end, "data": page.drag_data})
        page.call("Input.dispatchMouseEvent", {"type": "mouseReleased", "button": "left", "clickCount": 1, **end})
        page.call("Input.setInterceptDrags", {"enabled": False})
        dragged = [original[-1], *original[:-1]]
        page.wait(f"({node_order}).join(',') === {json.dumps(','.join(dragged))}")
        assert page.evaluate("[...document.querySelectorAll('.node-number')].map(number => number.textContent).join(',') === '03,02,01'")
        page.call("Page.reload", {"ignoreCache": True})
        page.wait("document.querySelector('#node-count')?.textContent === '3' && !document.querySelector('#loading').open")
        assert page.evaluate(node_order) == dragged

        page.evaluate("""(() => {
          const visible = [orderedNodeVariants().get(document.querySelector('.node-group').dataset.nodeHost)[0].node,
            orderedNodeVariants().get(document.querySelector('.node-group:last-child').dataset.nodeHost)[0].node];
          for (const node of visible) node.note = 'QA-visible-for-order';
          const search = document.querySelector('#search');
          search.value = 'QA-visible-for-order';
          search.dispatchEvent(new Event('input'));
          document.querySelector('[data-node-order]').focus();
        })()""")
        assert page.evaluate(node_order) == [dragged[0], dragged[2]]
        assert page.evaluate("[...document.querySelectorAll('.node-number')].map(number => number.textContent).join(',') === '03,01'")
        for phase in ("rawKeyDown", "keyUp"):
            page.call("Input.dispatchKeyEvent", {"type": phase, "key": " ", "code": "Space", "windowsVirtualKeyCode": 32})
        page.wait("document.querySelector('#node-order-actions').matches(':popover-open') && document.activeElement.dataset.nodeMove === 'down'", seconds=4)
        for phase in ("rawKeyDown", "keyUp"):
            page.call("Input.dispatchKeyEvent", {"type": phase, "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27})
        assert page.evaluate("!document.querySelector('#node-order-actions').matches(':popover-open') && document.activeElement.hasAttribute('data-node-order')")
        assert page.evaluate(node_order) == [dragged[0], dragged[2]]
        for phase in ("rawKeyDown", "keyUp"):
            page.call("Input.dispatchKeyEvent", {"type": phase, "key": " ", "code": "Space", "windowsVirtualKeyCode": 32})
        page.wait("document.activeElement.dataset.nodeMove === 'down'", seconds=4)
        for phase in ("rawKeyDown", "keyUp"):
            page.call("Input.dispatchKeyEvent", {"type": phase, "key": " ", "code": "Space", "windowsVirtualKeyCode": 32})
        assert page.evaluate(node_order) == [dragged[2], dragged[0]]
        assert page.evaluate("document.activeElement.closest('.node-group') === document.querySelector('.node-group:last-child')")
        page.evaluate("""(() => {
          const search = document.querySelector('#search');
          search.value = '';
          search.dispatchEvent(new Event('input'));
        })()""")
        assert page.evaluate(node_order) == list(reversed(dragged))
        assert (root / "chain-new.json").read_bytes() == before
        page.evaluate("localStorage.removeItem(nodeOrderKey())")
        page.call("Page.reload", {"ignoreCache": True})
        page.wait("document.querySelector('#node-count')?.textContent === '3' && !document.querySelector('#loading').open")
        assert page.evaluate(node_order) == original
        print("PASS drag and keyboard node ordering, stable hidden slots, descending numbers and reload persistence")
        page.evaluate("""(() => {
          window.qaUpstreamFetch = window.fetch.bind(window);
          window.qaUpstreamCalls = [];
          window.qaPauseDetection = true;
          window.qaPolicyBlocked = true;
          window.qaPolicyRepairs = 0;
          window.fetch = (url, options) => {
            if (url === '/api/terminal-script-policy') {
              const data = JSON.parse(options.body);
              if (data.confirm === 'qa-policy') {
                window.qaPolicyBlocked = false;
                window.qaPolicyRepairs++;
                return Promise.resolve(new Response(JSON.stringify({repaired: true})));
              }
              const blocked = window.qaPolicyBlocked;
              return Promise.resolve(new Response(JSON.stringify({account: 'Test', policy: blocked ? 'Restricted' : 'RemoteSigned',
                blocked, groupManaged: false, changePolicy: blocked, unblock: [], confirmation: blocked ? 'qa-policy' : null})));
            }
            if (url !== '/api/upstream') return window.qaUpstreamFetch(url, options);
            const data = JSON.parse(options.body);
            window.qaUpstreamCalls.push(data);
            if (data.operation === 'detect') {
              if (window.qaFailDetection)
                return Promise.resolve(new Response(JSON.stringify({error: 'internal_error', detail: 'scan failed'}), {status: 500}));
              const response = new Response(JSON.stringify({candidates: [
                {host: '127.0.0.1', port: 10808, name: 'v2rayN'},
                {host: '127.0.0.1', port: 10809, name: 'v2rayN'},
                {host: '::1', port: 7897, name: 'Clash Verge Rev'}
              ]}));
              if (window.qaPauseDetection)
                return new Promise(resolve => { window.qaFinishDetection = () => resolve(response); });
              return Promise.resolve(response);
            }
            if (data.operation === 'test' && Number(data.port) === 10808) {
              if (!window.qaV2rayReady)
                return Promise.resolve(new Response(JSON.stringify({error: 'upstream_probe_failed', detail: 'probe failed'}), {status: 400}));
              const response = new Response(JSON.stringify({ip: '192.0.2.41', latencyMs: 90, location: '中国 江苏 南京  移动',
                app: 'v2rayN', at: Date.now(), v2rayNode: {ip: '192.0.2.42', latencyMs: 180, location: '日本 东京  Example ISP'}}));
              if (window.qaPauseUpstreamTest)
                return new Promise(resolve => { window.qaFinishUpstreamTest = () => resolve(response); });
              return Promise.resolve(response);
            }
            return Promise.resolve(new Response(JSON.stringify({ip: '192.0.2.13', backup: 'demo', latencyMs: 123,
              location: '韩国 首尔  kt.com'})));
          };
        })()""")
        app_path = str(root / "v2rayN.exe")
        page.evaluate(f"""state.status.upstream = {{name: 'v2rayN', canOpenApp: true, applicationPath: {json.dumps(app_path)}}};
          renderUpstream();""")
        page.click("#upstream-label")
        page.wait("!document.querySelector('#upstream-label').disabled")
        page.click("#upstream-app-folder")
        page.wait("!document.querySelector('#upstream-app-folder').disabled && window.qaUpstreamCalls.length >= 2")
        assert page.evaluate(f"""window.qaUpstreamCalls.slice(0, 2).map(call => call.operation).join(',') === 'open-app,open-app-folder' &&
            window.qaUpstreamCalls.slice(0, 2).every(call => call.applicationPath === {json.dumps(app_path)})""")
        page.evaluate("refreshTerminalPolicy()")
        page.wait("document.querySelector('#terminal-policy').classList.contains('policy-warning')")
        assert page.evaluate("window.qaPolicyRepairs === 0 && document.querySelector('.folder-shortcuts #terminal-policy') !== null")
        page.click("#terminal-policy")
        page.wait("document.querySelector('#action-dialog').open && !document.querySelector('#action-confirm').classList.contains('hidden')")
        assert page.evaluate("window.qaPolicyRepairs === 0")
        page.click("#action-confirm")
        page.wait("window.qaPolicyRepairs === 1 && !document.querySelector('#action-dialog').open && !document.querySelector('#terminal-policy').classList.contains('policy-warning')")
        page.wait("!!document.querySelector('.folder-shortcuts #minimize-terminals:not(:disabled) svg')")
        page.click("#minimize-terminals")
        page.wait("!document.querySelector('#toast').classList.contains('hidden') && document.querySelector('#toast').textContent === t('noTerminalsToMinimize')")
        page.evaluate("""(() => {
          const original = window.fetch;
          window.fetch = (url, options) => {
            if (url !== '/api/agent-script' || JSON.parse(options.body).operation !== 'minimize-windows')
              return original(url, options);
            return new Promise(resolve => { window.qaFinishMinimize = () => {
              window.fetch = original;
              resolve(new Response(JSON.stringify({minimized: 2, failed: 0})));
            }; });
          };
        })()""")
        page.click('[data-tab="agentEnvironments"]')
        page.click("#minimize-terminals")
        page.wait("window.qaFinishMinimize && document.querySelector('#minimize-terminals:disabled[aria-busy=true]') !== null")
        assert page.evaluate("tab === 'agentEnvironments' && !document.querySelector('#loading').open")
        page.evaluate("qaFinishMinimize()")
        page.wait("!document.querySelector('#minimize-terminals').disabled && document.querySelector('#toast').textContent === t('terminalsMinimized', {minimized: 2})")
        page.click('[data-tab="nodes"]')
        print("PASS sidebar terminal minimization on multiple pages, empty and successful results, and nonblocking feedback")
        page.wait("document.querySelector('.brand-mark').naturalWidth > 0")
        assert page.evaluate("fetch('/static/img/ai-environment-manager.ico').then(response => response.ok && response.headers.get('Content-Type').startsWith('image/x-icon'))")
        assert page.evaluate("""document.querySelectorAll('#upstream-card-result .upstream-probe-item').length === 2 &&
            !document.querySelector('#upstream-card-result code')""")
        empty_upstream_height = page.evaluate("document.querySelector('#upstream-card-result').offsetHeight")
        page.click("#upstream-configure")
        page.wait("""window.qaFinishDetection && document.querySelector('#upstream-settings').inert &&
            document.querySelector('#upstream-detection-mask').offsetHeight > 0 &&
            !document.querySelector('#upstream-dialog .dialog-heading .close').disabled""")
        page.click("#upstream-dialog .dialog-heading .close")
        page.evaluate("window.qaPauseDetection = false; window.qaFinishDetection()")
        page.wait("""!document.querySelector('#upstream-dialog').open &&
            document.querySelector('#upstream-detection-mask').classList.contains('hidden')""")
        page.click("#upstream-configure")
        page.wait("document.querySelector('#upstream-dialog').open && document.querySelectorAll('#upstream-listener option').length === 4")
        assert page.evaluate("""!document.querySelector('#upstream-advanced').open &&
            !document.querySelector('#upstream-settings').inert &&
            [...document.querySelector('#upstream-candidate').options].filter(option => option.text === 'v2rayN').length === 1""")
        assert page.evaluate("document.querySelector('#upstream-candidate').value === '127.0.0.1:10808'")
        page.evaluate("window.qaFailDetection = true")
        page.click("#upstream-detect")
        page.wait("""!document.querySelector('#upstream-settings').inert &&
            document.querySelector('#upstream-detection-status').textContent.includes('scan failed')""")
        page.evaluate("window.qaFailDetection = false")
        page.click("#upstream-test")
        page.wait("document.querySelector('#upstream-error').textContent.includes('probe failed')")
        page.evaluate("window.qaV2rayReady = true; window.qaPauseUpstreamTest = true")
        page.click("#upstream-test")
        page.wait("""window.qaFinishUpstreamTest && document.querySelector('#upstream-test').getAttribute('aria-busy') === 'true' &&
            !document.querySelector('#loading').open && !document.querySelector('#upstream-settings').inert""")
        page.evaluate("window.qaPauseUpstreamTest = false; window.qaFinishUpstreamTest(); window.qaFinishUpstreamTest = null")
        page.wait("""document.querySelectorAll('#upstream-test-result .upstream-probe-item code').length === 2 &&
            !document.querySelector('#upstream-test').disabled""")
        assert page.evaluate("""(() => {
          const [routing, node] = document.querySelectorAll('#upstream-test-result .upstream-probe-item');
          const first = routing.getBoundingClientRect(), second = node.getBoundingClientRect();
          return routing.querySelector('.upstream-probe-title').textContent === t('upstreamRoutingResult', {app: 'v2rayN'}) &&
            routing.textContent.includes('192.0.2.41') && routing.querySelector('[data-region=CN]') &&
            node.textContent.includes('192.0.2.42') && node.querySelector('[data-region=JP]') &&
            first.right < second.left && Math.abs(first.top - second.top) < 1 &&
            getComputedStyle(routing).backgroundColor === getComputedStyle(node).backgroundColor &&
            getComputedStyle(routing).borderTopStyle === 'solid' && getComputedStyle(node).borderTopStyle === 'solid';
        })()""")
        assert page.evaluate("document.querySelector('#upstream-card-result').offsetHeight") == empty_upstream_height
        assert page.evaluate("""(() => {
          const time = document.querySelector('#upstream-last-test time');
          const clock = Date.now;
          try {
            Date.now = () => Date.parse(time.dateTime) + 5 * 60_000;
            updateTestAgeLabels();
            return time.textContent === '5分钟前';
          } finally { Date.now = clock; updateTestAgeLabels(); }
        })()""")
        page.evaluate("""const proxyCandidate = document.querySelector('#upstream-candidate');
          proxyCandidate.value = '[::1]:7897'; proxyCandidate.dispatchEvent(new Event('change'));""")
        assert page.evaluate("document.querySelector('#upstream-form').elements.host.value === '::1'")
        page.click("#upstream-test")
        page.wait("document.querySelector('#upstream-test-result').textContent.includes('192.0.2.13')")
        assert page.evaluate("""document.querySelector('#upstream-test-result .test-exit-flag[data-region=KR]') &&
            document.querySelector('#upstream-test-result .upstream-probe-carrier').textContent.includes('kt.com') &&
            document.querySelector('#upstream-test-result .upstream-probe-latency').textContent === '123 ms'""")
        page.click('[data-close="upstream-dialog"]')
        assert page.evaluate("!window.qaUpstreamCalls.some(call => call.operation === 'save')")
        page.evaluate("window.qaPauseUpstreamTest = true")
        page.click("#upstream-test-current")
        page.wait("""window.qaFinishUpstreamTest && document.querySelector('#upstream-test-current').getAttribute('aria-busy') === 'true' &&
            !document.querySelector('#loading').open""")
        assert page.evaluate("document.querySelector('#search').focus(); document.activeElement.id === 'search'")
        page.evaluate("window.qaPauseUpstreamTest = false; window.qaFinishUpstreamTest(); window.qaFinishUpstreamTest = null")
        page.wait("""!document.querySelector('#upstream-test-current').disabled &&
          document.querySelector('#upstream-last-test time')?.textContent === t('testJustNow')""")
        page.click("#upstream-configure")
        page.wait("document.querySelector('#upstream-candidate').value === '127.0.0.1:10808'")
        assert page.evaluate("document.querySelector('#upstream-form').elements.core.value === state.corePath")
        page.evaluate("""proxyCandidate.value = '[::1]:7897'; proxyCandidate.dispatchEvent(new Event('change'));
          document.querySelector('#upstream-form').requestSubmit();""")
        page.wait("!document.querySelector('#upstream-dialog').open")
        assert page.evaluate("""window.qaUpstreamCalls.some(call => call.operation === 'save' &&
            call.host === '::1' && call.port === '7897' && call.core === state.corePath)""")
        page.evaluate("window.fetch = window.qaUpstreamFetch")
        print("PASS upstream detection, candidate choice, test failure and success, cancel and staged save")
        assert page.evaluate("""(() => {
          const node = document.querySelector('.node-group');
          return node.querySelectorAll('table, .entry-operation').length === 0 &&
            ['node-note', 'copy-node', 'node-edit', 'node-delete'].every(action =>
              node.querySelector(`[data-action="${action}"] .icon`)?.getClientRects().length > 0) &&
            node.querySelector('.node-address-line [data-action=node-test] .icon') &&
            node.querySelector('.entry-files [data-action=entry-agent] .icon') &&
            node.querySelector('.entry-endpoints [data-action=edit-socks] .icon') &&
            node.querySelector('.entry-endpoints [data-action=edit-http] .icon') &&
            document.querySelectorAll('.node-table thead th').length === 4 &&
            !document.querySelector('[title]');
        })()""")
        hover_button = "document.querySelector('.entry-endpoints .unassigned-port [data-action=add-http]')"
        assert page.evaluate(f"{hover_button}.getAttribute('aria-label') === {hover_button}.dataset.tooltip")
        page.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": 1, "y": 1})
        point = page.evaluate(f"""(async () => {{
          const button = {hover_button};
          button.scrollIntoView({{block: 'nearest'}});
          await new Promise(requestAnimationFrame);
          const box = button.getBoundingClientRect();
          return {{x: box.x + box.width / 2, y: box.y + box.height / 2}};
        }})()""")
        page.call("Input.dispatchMouseEvent", {"type": "mouseMoved", **point})
        page.wait(f"!document.querySelector('#tooltip').hidden && document.querySelector('#tooltip').textContent === {hover_button}.dataset.tooltip")
        page.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": 1, "y": 1})
        page.wait("document.querySelector('#tooltip').hidden")
        page.evaluate(f"{hover_button}.focus()")
        page.wait("!document.querySelector('#tooltip').hidden")
        page.call("Input.dispatchKeyEvent", {"type": "rawKeyDown", "key": "Escape"})
        page.wait("document.querySelector('#tooltip').hidden")
        print("PASS node action placement, pointer and keyboard tooltips, no native titles")

        assert not page.evaluate("Boolean(document.querySelector('[data-tab=entries]'))")
        assert page.evaluate("document.querySelectorAll('.node-entry').length") == 5
        page.evaluate("""(() => {
          const fetchOriginal = window.fetch.bind(window);
          const replies = [
            {SOCKS: {ok: true, ip: '203.0.113.9', latencyMs: 123},
              HTTP: {ok: false, ip: '203.0.113.10', expected: '203.0.113.9', latencyMs: 259},
              locations: {'203.0.113.9': {location: '日本 Demo City / Demo ISP'},
                          '203.0.113.10': {error: 'Lookup unavailable'}}},
            {SOCKS: {ok: true, ip: '203.0.113.11', latencyMs: 123}, HTTP: {ok: true, ip: '203.0.113.11', latencyMs: 259},
              locations: {'203.0.113.11': {location: '韩国 Shared City / Shared ISP'}}}
          ];
          window.qaTestRequests = 0;
          window.fetch = (url, options) => {
            if (url !== '/api/test') return fetchOriginal(url, options);
            window.qaTestRequests++;
            const terminal = JSON.parse(options.body).id === 'in-term-3-socks';
            const reply = terminal
              ? replies.shift() : {SOCKS: {ok: false, error: 'Legacy connection timed out'}};
            const response = new Response(JSON.stringify(reply));
            if (terminal && replies.length === 1) {
              return new Promise(resolve => { window.qaFinishTest = () => resolve(response); });
            }
            return Promise.resolve(response);
          };
        })()""")
        tested_node = '.node-group:has([data-action=node-test][data-id=out-3])'
        tested_pair = f'{tested_node} .node-entry:has([data-action=edit-http])'
        test_button = f'{tested_node} [data-action=node-test]'
        page.click(test_button)
        page.wait("Boolean(window.qaFinishTest) && window.qaTestRequests === 2")
        assert page.evaluate(f"!!document.querySelector('{tested_node} .node-test-pending') && !document.querySelector('#loading').open")
        assert page.evaluate(f"""document.querySelectorAll('.node-test-pending').length === 1 &&
            getComputedStyle(document.querySelector('{tested_node} .node-test-pending'), '::before').animationName === 'spin'""")
        page.call("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-reduced-motion", "value": "reduce"}]})
        assert page.evaluate(f"getComputedStyle(document.querySelector('{tested_node} .node-test-pending'), '::before').animationName === 'none'")
        page.call("Emulation.setEmulatedMedia", {"features": []})
        assert page.evaluate(f"document.querySelector('{test_button}').getAttribute('aria-disabled') === 'true'")
        page.click(test_button)
        assert page.evaluate("window.qaTestRequests") == 2
        page.click('[data-action=node-note][data-id=out-2]')
        assert page.evaluate("document.querySelector('#note-dialog').open")
        page.evaluate("window.qaFinishTest()")
        page.wait("document.querySelector('.node-identity .node-test')?.textContent.includes('Demo City / Demo ISP')")
        assert page.evaluate("!document.querySelector('.node-test-pending')")
        assert page.evaluate("document.querySelector('#note-dialog').open && document.activeElement.name === 'note'")
        page.click('[data-close="note-dialog"]')
        assert page.evaluate("document.querySelector('.node-test').textContent.includes('203.0.113.10')")
        assert page.evaluate(f"""(() => {{
          const pair = document.querySelector('{tested_pair}');
          return pair.querySelector('.copyable-port[data-test-outcome=passed]:has([data-action=edit-socks]) .port-test-marker') &&
            pair.querySelector('.copyable-port[data-test-outcome=failed]:has([data-action=edit-http]) .port-value').dataset.tooltip.includes('203.0.113.9') &&
            Boolean(document.querySelector('{tested_node} .node-heading-main + time[datetime]'));
        }})()""")
        assert page.evaluate(rf"""(() => {{
          const node = document.querySelector('{tested_node}');
          const time = node.querySelector('.node-test-time');
          const result = node.querySelector('.node-tests');
          const heading = node.querySelector('.node-heading');
          return time.textContent.trim() === t('testJustNow') &&
            /\d{{4}}.*\d{{2}}:\d{{2}}:\d{{2}}/.test(time.dataset.tooltip) &&
            result.getBoundingClientRect().top - heading.getBoundingClientRect().bottom >= 9 &&
            getComputedStyle(result).backgroundColor === 'rgba(0, 0, 0, 0)' &&
            result.querySelector('.test-exit-address.good code').textContent === '203.0.113.9' &&
            result.querySelector('.test-exit-address.bad code').textContent === '203.0.113.10' &&
            result.querySelector('.test-exit-address.good [data-region=JP]') &&
            !result.querySelector('.test-exit-address.bad .test-exit-flag') &&
            !result.textContent.includes('123 ms') && !result.textContent.includes('259 ms');
        }})()""")
        assert page.evaluate(f"""(() => {{
          const time = document.querySelector('{tested_node} .node-test-time');
          const timestamp = Date.parse(time.dateTime);
          const clock = Date.now;
          const tooltip = time.dataset.tooltip;
          try {{
            Date.now = () => timestamp + 5 * 60_000;
            document.dispatchEvent(new Event('visibilitychange'));
            return time === document.querySelector('{tested_node} .node-test-time') &&
              time.textContent.trim() === '5\u5206\u949f\u524d' && time.dataset.tooltip === tooltip &&
              testAgeLabel(timestamp, timestamp + 2 * 3_600_000) === '2\u5c0f\u65f6\u524d' &&
              testAgeLabel(timestamp, timestamp + 3 * 86_400_000) === '3\u5929\u524d';
          }} finally {{
            Date.now = clock;
            document.dispatchEvent(new Event('visibilitychange'));
          }}
        }})()""")
        page.evaluate("document.querySelector('#search').value='demo isp 203.0.113.9 123 ms';document.querySelector('#search').dispatchEvent(new Event('input'))")
        assert page.evaluate(f"document.querySelectorAll('.node-group').length === 1 && !!document.querySelector('{tested_node}')")
        page.evaluate("document.querySelector('#search').value='';document.querySelector('#search').dispatchEvent(new Event('input'))")
        page.click(test_button)
        page.wait("document.querySelector('.node-test')?.textContent.includes('Shared City / Shared ISP')")
        assert page.evaluate("document.querySelectorAll('.node-test code').length") == 1
        assert page.evaluate(f"""(() => {{
          const pair = document.querySelector('{tested_pair}');
          return [['socks', '123 ms'], ['http', '259 ms']].every(([protocol, time]) => {{
            const copy = pair.querySelector(`[data-action=copy-${{protocol}}]`);
            const latency = copy.parentElement.nextElementSibling;
            const address = copy.closest('.copyable-port').querySelector('.port-value');
            const button = copy.getBoundingClientRect();
            const measure = latency.getBoundingClientRect();
            return latency.textContent === time && latency.matches('.port-latency') &&
              address.scrollWidth <= address.clientWidth &&
              measure.left >= button.right && Math.abs(measure.top + measure.height / 2 - button.top - button.height / 2) < 2;
          }});
        }})()""")
        assert page.evaluate(f"document.querySelectorAll('{tested_pair} .copyable-port[data-test-outcome=passed]').length === 2")
        assert not page.evaluate("document.querySelector('#action-dialog').open")
        print("PASS per-node testing keeps other controls available, updates relative test times, and supports fuzzy search")
        page.call("Page.reload", {"ignoreCache": True})
        page.wait("document.querySelector('.node-test')?.textContent.includes('Shared City / Shared ISP') && !document.querySelector('#loading').open")
        assert page.evaluate("""document.querySelector('.node-address-line .test-exit-flag[data-region=KR] + .address') &&
            !document.querySelector('.node-test .test-exit-flag')""")
        assert page.evaluate("""(() => {
          const flag = getComputedStyle(document.querySelector('.node-address-line .test-exit-flag'));
          return flag.width === '25px' && flag.height === '17.5px' && flag.backgroundPosition === '-425px -175px';
        })()""")
        assert page.evaluate("""fetch('/static/img/region-flags.png').then(response =>
            response.ok && response.headers.get('Content-Type') === 'image/png')""")
        assert not page.evaluate("document.querySelector('.node-test').textContent.includes('203.0.113.9')")
        print("PASS reload retains the latest test result for the entry")

        page.evaluate("""(() => {
          const at = Date.now();
          const store = (id, result) => saveTestResult(id, {at, startedAt: at, configRevision: state.configRevision, result});
          store('in-term-2-socks', {
            SOCKS: {ok: false, ip: '203.0.113.20', expected: '203.0.113.21'},
            HTTP: {ok: false, error: 'timeout'},
            locations: {'203.0.113.20': {location: 'Japan Tokyo'}}
          });
          store('in-1', {SOCKS: {ok: false, ip: '203.0.113.30', expected: '203.0.113.31'},
            locations: {'203.0.113.30': {location: 'United States Seattle'}}});
          renderTable();
        })()""")
        enhanced_picker = page.evaluate("getComputedStyle(document.querySelector('#node-region-filter')).appearance === 'base-select'")
        if enhanced_picker:
            assert page.evaluate("""(() => {
              const select = document.querySelector('#node-region-filter');
              return Array.from(select.options).every(option => !option.value ||
                option.firstElementChild?.dataset.region === option.value &&
                option.firstElementChild.style.getPropertyValue('--flag-column') && option.text.length > 0);
            })()""")
            page.open_select("#node-region-filter")
            assert page.evaluate("""Array.from(document.querySelectorAll('#node-region-filter option .test-exit-flag')).every(
              flag => flag.getBoundingClientRect().width > 0 && getComputedStyle(flag).backgroundImage.includes('region-flags.png'))""")
            page.close_select("#node-region-filter")
        page.evaluate("""(() => {
          for (const [selector, value] of [['#node-region-filter', 'JP'], ['#node-test-filter', 'failed']]) {
            const select = document.querySelector(selector);
            select.value = value;
            select.dispatchEvent(new Event('change'));
          }
        })()""")
        page.wait("document.querySelectorAll('.node-group').length === 1 && !document.querySelector('#retry-failed').disabled")
        page.call("Page.reload", {"ignoreCache": True})
        page.wait("""document.querySelector('#node-region-filter')?.value === 'JP' &&
            document.querySelector('#node-test-filter')?.value === 'failed' &&
            document.querySelector('.node-group [data-action=node-test]')?.dataset.id === 'out-2' &&
            !document.querySelector('#loading').open""")
        if enhanced_picker:
            assert page.evaluate("""(() => {
              const flag = document.querySelector('#node-region-filter selectedcontent .test-exit-flag[data-region=JP]');
              return flag?.getBoundingClientRect().width === 25 && getComputedStyle(flag).backgroundPosition === '-375px -157.5px';
            })()""")
        page.evaluate("""(() => {
          const fetchOriginal = window.fetch.bind(window);
          window.qaRetestRequests = [];
          window.qaRetestFinishes = [];
          window.fetch = (url, options) => {
            if (url !== '/api/test') return fetchOriginal(url, options);
            const {id} = JSON.parse(options.body);
            window.qaRetestRequests.push(id);
            const probe = {ok: true, ip: '203.0.113.20'};
            const result = {SOCKS: probe, locations: {'203.0.113.20': {location: 'Japan Tokyo'}}};
            if (id === 'in-term-2-socks') result.HTTP = probe;
            return new Promise(resolve => window.qaRetestFinishes.push(
              () => resolve(new Response(JSON.stringify(result)))));
          };
        })()""")
        page.click("#retry-failed")
        page.wait("window.qaRetestRequests.length === 2")
        assert set(page.evaluate("window.qaRetestRequests")) == {"in-2", "in-term-2-socks"}
        assert page.evaluate("""document.querySelector('#retry-failed').disabled &&
            document.querySelector('#retry-failed').textContent.includes('0/1') &&
            !document.querySelector('#loading').open""")
        page.click('[data-tab=agentEnvironments]')
        assert page.evaluate("document.querySelector('#node-filters').classList.contains('hidden')")
        page.evaluate("window.qaRetestFinishes.forEach(finish => finish())")
        page.wait("retestBatch === null && document.querySelector('[data-tab=agentEnvironments]').matches('.active')")
        page.click('[data-tab=nodes]')
        assert page.evaluate("document.querySelectorAll('.node-group').length === 0")
        page.evaluate("""(() => {
          const status = document.querySelector('#node-test-filter');
          status.value = 'passed';
          status.dispatchEvent(new Event('change'));
        })()""")
        assert page.evaluate("document.querySelector('.node-group [data-action=node-test]').dataset.id === 'out-2'")
        page.evaluate("""for (const selector of ['#node-region-filter', '#node-test-filter']) {
          const select = document.querySelector(selector);
          select.value = '';
          select.dispatchEvent(new Event('change'));
        }""")
        print("PASS combined exit-region and status filters persist, and batch retest runs only matching failed nodes while navigation stays available")

        original_mtime = (root / "chain-new.json").stat().st_mtime_ns
        exports = {}
        homes = []
        chosen_parent = root / "chosen-parent"
        chosen_parent.mkdir()
        page.evaluate("""(() => {
          const fetchOriginal = window.fetch.bind(window);
          window.qaOpenedFolders = [];
          window.qaScriptOperations = [];
          window.fetch = (url, options) => {
            const payload = JSON.parse(options?.body || '{}');
            if (url === '/api/agent-environment' && payload.operation === 'pick-folder') {
              return Promise.resolve(new Response(JSON.stringify({path: window.qaPickPath || ''})));
            }
            if (url === '/api/open-folder' || (url === '/api/agent-environment' && payload.operation === 'open')) {
              window.qaOpenedFolders.push(payload.folder || payload.id);
              return Promise.resolve(new Response('{}'));
            }
            if (url === '/api/agent-script' && ['run', 'edit', 'folder'].includes(payload.operation)) {
              window.qaScriptOperations.push(payload);
              return Promise.resolve(new Response('{}'));
            }
            if (url === '/api/agent-script' && payload.operation === 'pick-app') {
              return Promise.resolve(new Response(JSON.stringify({path: window.qaPickedApps?.[payload.field] || ''})));
            }
            return fetchOriginal(url, options);
          };
        })()""")
        for agent, suffix in (("codex", "Codex"), ("codex", "Codex"), ("claude", "Claude"), ("gemini", "Gemini")):
            previous = {p.name: p.read_bytes() for p in (root / "startWtByProxyBat").glob(f"*-{suffix}*.bat")}
            page.click('[data-action="entry-agent"]')
            page.click("#agent-create-environment")
            if enhanced_picker and not homes:
                vendor_picker = '#environment-form select[name="agent"]'
                page.open_select(vendor_picker)
                page.wait("""(() => {
                  const vendor = document.querySelector('#environment-form').elements.agent;
                  const logos = ['claude-code', 'codex', 'gemini', 'antigravity'];
                  return [...vendor.options].length === logos.length && [...vendor.options].every((option, i) => {
                    const logo = option.querySelector('img');
                    return logo?.src.endsWith(`/${logos[i]}.png`) && logo.naturalWidth > 0 && logo.getBoundingClientRect().width > 0;
                  });
                })()""")
                page.close_select(vendor_picker)
                assert page.evaluate("document.querySelector('#environment-dialog').open")
            page.evaluate(f"document.querySelector('#environment-form').elements.agent.value={json.dumps(agent)};document.querySelector('#environment-form').elements.agent.dispatchEvent(new Event('change'))")
            parent = root / "agent-profiles"
            if not homes:
                parent = chosen_parent
                page.evaluate(f"window.qaPickPath={json.dumps(str(chosen_parent))}")
                page.click("#environment-parent-pick")
            page.wait("document.querySelector('#environment-form').elements.expectedHome.value && !document.querySelector('#loading').open")
            if enhanced_picker:
                vendor_icon = {"claude": "claude-code", "codex": "codex", "gemini": "gemini"}[agent]
                page.wait(f"""document.querySelector('#environment-form select selectedcontent img')?.src.endsWith('/{vendor_icon}.png')""")
            selected_home = page.evaluate("document.querySelector('#environment-form').elements.expectedHome.value")
            assert Path(selected_home).parent == parent
            assert Path(selected_home).name.startswith({'claude': '.claude-', 'codex': '.codex-', 'gemini': 'gemini-'}[agent])
            page.evaluate("document.querySelector('#environment-form').requestSubmit()")
            page.wait("!document.querySelector('#environment-dialog').open && !document.querySelector('#agent-form button[type=submit]').disabled")
            picker = '#agent-form select[name="environmentId"]'
            directory = json.dumps(selected_home)
            if enhanced_picker:
                page.wait(f"""document.querySelector('#agent-form select selectedcontent img')?.src.endsWith('/{vendor_icon}.png')""")
                assert page.evaluate(f"document.querySelector('#agent-form selectedcontent .environment-option-path').textContent === {directory}")
                if not homes:
                    page.open_select(picker)
                    assert page.evaluate(f"""(() => {{
                      const select = document.querySelector({json.dumps(picker)});
                      const option = select.selectedOptions[0];
                      const path = option.querySelector('.environment-option-path');
                      return path.textContent === {directory} && path.getBoundingClientRect().width > 0 &&
                        [...select.options].filter(item => item.value).every(item =>
                          /^[A-Za-z]:[\\\\/]/.test(item.querySelector('.environment-option-path')?.textContent));
                    }})()""")
                    page.close_select(picker)
            else:
                assert page.evaluate(f"document.querySelector({json.dumps(picker)}).selectedOptions[0].text.includes({directory})")
            page.evaluate("document.querySelector('#agent-form').requestSubmit()")
            page.wait("!document.querySelector('#loading').open && document.querySelector('#action-dialog').open")
            current = {p.name: p.read_bytes() for p in (root / "startWtByProxyBat").glob(f"*-{suffix}*.bat")}
            assert len(current) == len(previous) + 1
            assert all(current[name] == data for name, data in previous.items())
            created = next(data for name, data in current.items() if name not in previous)
            encoded = re.search(rb"-AgentHomeBase64 (\S+)", created)[1]
            profile = Path(base64.b64decode(encoded).decode('utf-8'))
            assert profile.parent == parent and profile.is_dir()
            assert profile == Path(selected_home)
            assert profile not in homes
            homes.append(profile)
            assert not (profile / 'workspace').exists()
            assert not (profile / 'agent-profile.json').exists()
            if agent == 'codex':
                settings = tomllib.loads((profile / 'config.toml').read_text('utf-8'))
                assert settings['cli_auth_credentials_store'] == 'file'
            elif agent == 'claude':
                assert json.loads((profile / 'settings.json').read_text('utf-8'))['forceLoginMethod'] == 'claudeai'
            else:
                assert (profile / '.gemini' / 'settings.json').is_file()
            assert (root / "chain-new.json").stat().st_mtime_ns == original_mtime
            page.click('[data-close="action-dialog"]')
        assert len(list((root / "startWtByProxyBat").glob("*-Codex*.bat"))) == 2
        assert len(list((root / "startWtByProxyBat").glob("*-Claude*.bat"))) == 1
        assert len(list((root / "startWtByProxyBat").glob("*-Gemini*.bat"))) == 1
        assert not (root / "agent-homes.json").exists()
        assert page.evaluate("""(() => {
          const files = [...document.querySelectorAll('.node-group:first-of-type .script-pair')];
          const agents = ['codex', 'codex', 'claude-code', 'gemini'];
          return files.length === agents.length && files.every((file, index) => {
            const badge = file.querySelector('.script-icon .environment-logo');
            const path = scriptWindowKey(file.querySelector('.script-link').dataset.id);
            const owner = state.agentEnvironments.find(env => env.scripts.some(s => scriptWindowKey(s.file) === path));
            return owner && file.querySelector('[data-action=env-open]')?.dataset.id === owner.id &&
              badge?.src.endsWith(`/${agents[index]}.png`) && getComputedStyle(badge).position === 'absolute';
          });
        })()""")
        page.click('[data-action="edit-socks"]')
        assert page.evaluate("document.querySelector('#entry-form').elements.claudeHome === undefined")
        assert page.evaluate("document.querySelector('#entry-form').elements.nodeId.type === 'hidden'")
        assert page.evaluate("document.querySelector('#entry-target-address').textContent === '203.0.113.33'")
        page.click('[data-close="entry-dialog"]')
        exports = {str(p.relative_to(root)): p.read_bytes() for p in [*root.glob("startWtByProxy-*-*.bat"), *(root / "startWtByProxyBat").glob("*.bat")]}
        print("PASS vendor-based directory creation from node, including a chosen parent folder")
        page.click('[data-tab="nodes"]')

        page.click("#add")
        assert page.evaluate("!document.querySelector('#node-form').elements.terminalSocksPort")
        page.evaluate("document.querySelector('#node-line').value='192.0.2.77:1080:test-user:test:password'")
        page.click("#parse")
        page.wait("!document.querySelector('#loading').open")
        assert page.evaluate("""(() => {
          const field = document.querySelector('#node-form').elements.proxyCredential;
          return field.value === 'test:password' && field.type === 'text' &&
            field.autocomplete === 'off' && !document.querySelector('input[type=password]');
        })()""")
        page.evaluate("document.querySelector('#node-form').elements.note.value='Browser QA note';document.querySelector('#node-form').requestSubmit()")
        page.wait("document.querySelector('#node-count').textContent === '4' && !document.querySelector('#loading').open")
        assert not (root / "startWtByProxy-192.0.2.77.bat").exists()
        assert page.evaluate("document.querySelectorAll('.node-entry').length") == 6
        assert page.evaluate("""(() => {
          const node = document.querySelector('.node-group');
          const endpoints = [...node.querySelectorAll('.copyable-port')];
          return endpoints.length === 2 && endpoints[0].textContent.includes('SOCKS5') &&
            endpoints[1].textContent.includes('HTTP') && !node.querySelector('.unassigned-port');
        })()""")
        assert page.evaluate("document.querySelector('.node-note').textContent.includes('Browser QA note')")
        assert page.evaluate(f"document.querySelector('{tested_node} .node-test.stale').textContent.includes('Shared City / Shared ISP')")
        assert page.evaluate(f"""(() => {{
          const node = document.querySelector('{tested_node}');
          const flag = node.querySelector('.node-address-line .test-exit-flag[data-region=KR]');
          return flag?.nextElementSibling.matches('.address') && flag.getAttribute('aria-label').includes(t('previousTest')) &&
            !node.querySelector('.node-test.stale .test-exit-flag[data-region=KR]');
        }})()""")
        assert page.evaluate(f"!document.querySelector('{tested_pair} .copyable-port[data-test-outcome]')")
        config_mtime = (root / "chain-new.json").stat().st_mtime_ns
        page.evaluate("""(() => {
          const previousFetch = window.fetch;
          window.qaNoteRequests = [];
          window.fetch = (url, options) => {
            if (['/api/state', '/api/save-note', '/api/save-node'].includes(url)) qaNoteRequests.push(url);
            return previousFetch(url, options);
          };
        })()""")
        page.click(".node-group [data-action=node-note]")
        page.evaluate("document.querySelector('#note-form').elements.note.value='Updated QA note';document.querySelector('#note-form').requestSubmit()")
        page.wait("!document.querySelector('#note-dialog').open && !document.querySelector('#loading').open")
        assert (root / "chain-new.json").stat().st_mtime_ns == config_mtime
        assert page.evaluate("document.querySelector('.node-note').textContent.includes('Updated QA note')")
        assert page.evaluate("document.querySelector('#toast').textContent === t('noteSaved')")
        backups = len(list((root / 'backups').iterdir()))
        page.click(".node-group [data-action=node-note]")
        page.evaluate("document.querySelector('#note-form').requestSubmit()")
        page.wait("!document.querySelector('#note-dialog').open && !document.querySelector('#loading').open")
        assert page.evaluate("document.querySelector('#toast').textContent === t('noteUnchanged')")
        assert len(list((root / 'backups').iterdir())) == backups
        page.click(".node-group [data-action=node-edit]")
        page.wait("document.querySelector('#node-dialog').open")
        note = (
            "Updated QA note from edit: (https://example.test/docs?q=1&lang=en), "
            "docs.example.test; 192.0.2.15:8080, http://[2001:db8::1]:8080/a. "
            "mail@example.test ftp://files.example.test javascript://bad.example.test <img>"
        )
        page.evaluate(f"document.querySelector('#node-form').elements.note.value={json.dumps(note)};document.querySelector('#node-form').requestSubmit()")
        page.wait("!document.querySelector('#node-dialog').open && !document.querySelector('#loading').open")
        assert page.evaluate(f"document.querySelector('#toast').textContent === t('noteSaved') && document.querySelector('.node-note').textContent === {json.dumps(note)}")
        assert page.evaluate("""(() => {
          const note = document.querySelector('.node-note');
          const links = [...note.querySelectorAll('a')];
          return !note.querySelector('img') && links.every(link => link.target === '_blank' && link.rel.includes('noopener')) &&
            links.map(link => link.href).join('|') === 'https://example.test/docs?q=1&lang=en|https://docs.example.test/|http://192.0.2.15:8080/|http://[2001:db8::1]:8080/a';
        })()""")
        assert (root / "chain-new.json").stat().st_mtime_ns == config_mtime
        assert page.evaluate("qaNoteRequests.join(',') === '/api/save-note,/api/save-note,/api/save-node' && state.backups[0].label === 'save-node' && state.backups[1].label === 'save-note'")
        print("PASS note saves update the list and backups without another state request")
        page.evaluate("""window.originalNumbers = [...document.querySelectorAll('.node-group')].map(group => group.querySelector('.node-number').textContent);
          document.querySelector('#search').value='203.0.113.33';document.querySelector('#search').dispatchEvent(new Event('input'));""")
        assert page.evaluate("document.querySelector('.node-number').textContent === window.originalNumbers[1]")
        page.evaluate("document.querySelector('#search').value='Updated QA note';document.querySelector('#search').dispatchEvent(new Event('input'))")
        assert page.evaluate("document.querySelectorAll('.node-group').length") == 1
        page.evaluate("document.querySelector('#search').value='';document.querySelector('#search').dispatchEvent(new Event('input'))")
        print("PASS new node automatically creates one SOCKS5 and one HTTP port without a generic BAT")

        page.click(".node-group [data-action=node-edit]")
        page.wait("document.querySelector('#node-dialog').open && document.querySelector('#node-form').elements.proxyCredential.value === 'test:password'")
        page.evaluate("document.querySelector('#node-form').elements.host.value='192.0.2.88';document.querySelector('#node-form').requestSubmit()")
        page.wait("!document.querySelector('#loading').open && !document.querySelector('#node-dialog').open")
        assert not (root / "startWtByProxy-192.0.2.88.bat").exists()
        assert not (root / "startWtByProxy-192.0.2.77.bat").exists()
        print("PASS editing the upstream IP does not generate a generic BAT")

        assert page.evaluate("document.querySelectorAll('.node-group').length") == 4
        for protocol, port in (("socks", 24991), ("http", 24992)):
            other = "http" if protocol == "socks" else "socks"
            initial_other = page.evaluate(f"document.querySelector('.node-group .copyable-port:has([data-action=edit-{other}]) code').textContent")
            page.click(f".node-group [data-action=edit-{protocol}]")
            assert page.evaluate(f"document.activeElement.name === '{protocol}Port'")
            assert page.evaluate(f"document.querySelector('#entry-form').elements.{other}Port.disabled")
            assert page.evaluate("document.querySelector('#entry-delete').classList.contains('hidden')")
            page.evaluate(f"document.querySelector('#entry-form').elements.{protocol}Port.value='{port}';document.querySelector('#entry-form').requestSubmit()")
            page.wait("!document.querySelector('#loading').open && !document.querySelector('#entry-dialog').open")
            assert page.evaluate(f"document.querySelector('.node-group .copyable-port:has([data-action=edit-{protocol}]) code').textContent === '127.0.0.1:{port}'")
            assert page.evaluate(f"document.querySelector('.node-group .copyable-port:has([data-action=edit-{other}]) code').textContent") == initial_other
        assert not (root / "startWtByProxy-192.0.2.88.bat").exists()
        print("PASS entry port editing updates the displayed addresses without creating a BAT")

        previous_config = (root / "chain-new.json").read_bytes()
        page.click(".entry-endpoints [data-action=add-http]")
        assert page.evaluate("document.querySelector('#action-description').textContent.includes('192.0.2.31') && document.querySelector('#action-description').textContent.includes('127.0.0.1:20001')")
        page.click('[data-close="action-dialog"]')
        assert (root / "chain-new.json").read_bytes() == previous_config
        page.click(".entry-endpoints [data-action=add-http]")
        page.click("#action-confirm")
        page.wait("!document.querySelector('#loading').open && !document.querySelector('#action-dialog').open")
        assert not (root / "startWtByProxy-192.0.2.31.bat").exists()
        assert page.evaluate("""(() => {
          const node = [...document.querySelectorAll('.node-group')].find(group => group.textContent.includes('192.0.2.31'));
          return node.querySelectorAll('.copyable-port').length === 2 &&
            node.textContent.includes('127.0.0.1:20001') && !node.querySelector('.unassigned-port');
        })()""")
        before_inbounds = json.loads(previous_config)["inbounds"]
        after_inbounds = json.loads((root / "chain-new.json").read_bytes())["inbounds"]
        assert after_inbounds[:-1] == before_inbounds and after_inbounds[-1]["protocol"] == "http"
        print("PASS local HTTP plus preserves the existing SOCKS5 inlet and adds only HTTP")
        page.evaluate("saved('save-entry', {nodeId: 'out-1', kind: 'terminal'})")
        legacy_node = '.node-group:has([data-id="out-1"][data-action="node-test"])'
        page.evaluate("""(() => {
          const original = window.fetch;
          window.qaTestedEntries = [];
          window.fetch = (url, options) => {
            if (url !== '/api/test') return original(url, options);
            window.qaTestedEntries.push(JSON.parse(options.body).id);
            return Promise.resolve(new Response(JSON.stringify({SOCKS: {ok: true, ip: '203.0.113.11'}})));
          };
        })()""")
        page.click(f"{legacy_node} [data-action=node-test]")
        page.wait("window.qaTestedEntries.length === 2 && !document.querySelector('#loading').open")
        assert len(set(page.evaluate("window.qaTestedEntries"))) == 2
        page.click(f"{legacy_node} [data-action=edit-http]:not([data-id=in-1])")
        page.click("#entry-delete")
        page.click('[data-close="action-dialog"]')
        assert page.evaluate("document.querySelector('#entry-dialog').open")
        page.click("#entry-delete")
        page.click("#action-confirm")
        page.wait("!document.querySelector('#loading').open && !document.querySelector('#entry-dialog').open")
        assert page.evaluate(f"document.querySelectorAll('{legacy_node} .copyable-port').length") == 2
        print("PASS one node test covers both legacy entries, and single-entry deletion preserves the node")

        page.click('[data-tab="nodes"]')
        page.click(".node-group [data-action=node-delete]")
        page.click("#action-confirm")
        page.wait("document.querySelector('#node-count').textContent === '3' && !document.querySelector('#loading').open")
        assert not (root / "startWtByProxy-192.0.2.88.bat").exists()
        print("PASS delete confirmation removes the node and entries")

        # Restore the oldest snapshot, from before adding the test node.
        page.click('[data-tab="backups"]')
        page.evaluate("Array.from(document.querySelectorAll('[data-action=restore]')).at(-1).click()")
        page.click("#action-confirm")
        page.wait("!document.querySelector('#loading').open && !document.querySelector('#action-dialog').open")
        assert (root / "chain-new.json").read_bytes() == before
        print("PASS restore backup returns exact original configuration")
        assert all((root / name).read_bytes() == data for name, data in exports.items())
        print("PASS configuration restore preserves generated Agent scripts")

        page.click('[data-tab="agentEnvironments"]')
        page.wait("""['claude-code.png', 'codex.png', 'gemini.png', 'antigravity.png'].every(filename =>
            [...document.querySelectorAll('.environment-row .environment-logo')].some(logo => logo.src.endsWith(filename) && logo.naturalWidth > 0))""")
        assert page.evaluate("document.querySelectorAll('.environment-row').length >= 5")
        assert page.evaluate("document.querySelector('.environment-row:last-child td:nth-child(2)').textContent.includes('antigravity-cli')")
        page.click('.environment-row:last-child [data-action="env-edit"]')
        assert page.evaluate("document.querySelector('#environment-fixed-home').textContent.includes('antigravity-cli')")
        page.evaluate("document.querySelector('#environment-form').elements.name.value='Windows agy';document.querySelector('#environment-form').requestSubmit()")
        page.wait("!document.querySelector('#environment-dialog').open && document.querySelector('.environment-row:last-child .environment-name').textContent.includes('Windows agy')")
        page.call("Emulation.setDeviceMetricsOverride", {"width": 1360, "height": 900, "deviceScaleFactor": 1, "mobile": False})
        assert page.evaluate("""(() => {
          const actions = [...document.querySelector('.environment-actions').querySelectorAll('button')];
          return actions.length === 4 && new Set(actions.map(button => button.offsetTop)).size === 1;
        })()""")
        page.call("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844, "deviceScaleFactor": 1, "mobile": True})
        assert page.evaluate("""(() => {
          const actions = document.querySelector('.environment-actions');
          return actions.querySelectorAll('button').length === 4 && actions.scrollWidth <= actions.clientWidth;
        })()""")
        page.call("Emulation.clearDeviceMetricsOverride")
        print("PASS environment action buttons fit on one desktop row and wrap within the mobile table")
        page.click("#add")
        page.evaluate("""(() => {
          const vendor = document.querySelector('#environment-form').elements.agent;
          vendor.value = 'codex';
          vendor.dispatchEvent(new Event('change'));
        })()""")
        page.wait("document.querySelector('#environment-form').elements.expectedHome.value")
        team_home = page.evaluate("document.querySelector('#environment-form').elements.expectedHome.value")
        team_suffix = "Codex-" + Path(team_home).name.removeprefix(".codex-")
        page.evaluate("document.querySelector('#environment-form').requestSubmit()")
        page.wait(f"!document.querySelector('#environment-dialog').open && state.agentEnvironments.some(item => item.home === {json.dumps(team_home)})")
        team_id = page.evaluate(f"state.agentEnvironments.find(item => item.home === {json.dumps(team_home)}).id")
        team_edit = f'.environment-row [data-action="env-edit"][data-id="{team_id}"]'
        page.click(team_edit)
        page.evaluate("document.querySelector('#environment-form').elements.name.value='Browser Team';document.querySelector('#environment-form').requestSubmit()")
        page.wait("!document.querySelector('#environment-dialog').open && document.querySelector('.environment-row').textContent.includes('Browser Team')")
        page.click('.environment-row [data-action="env-note"]')
        assert page.evaluate(f"document.querySelector('#note-target').textContent === 'Browser Team' && document.querySelector('#note-target-directory').textContent === {json.dumps(team_home)} && document.activeElement.name === 'note'")
        page.evaluate("document.querySelector('#note-form').elements.note.value='Discarded environment note'")
        page.click('#note-dialog .dialog-actions [data-close="note-dialog"]')
        assert not page.evaluate("!!document.querySelector('.environment-row:first-child .environment-note')")
        page.click('.environment-row [data-action="env-note"]')
        page.evaluate("document.querySelector('#note-form').elements.note.value='Dedicated QA profile';document.querySelector('#note-form').requestSubmit()")
        page.wait("!document.querySelector('#note-dialog').open && !document.querySelector('#loading').open && document.querySelector('.environment-note')?.textContent === 'Dedicated QA profile'")
        assert page.evaluate("document.querySelector('#toast').textContent === t('noteSaved') && document.activeElement.dataset.action === 'env-note'")
        page.evaluate("document.querySelector('#search').value='Dedicated QA profile';document.querySelector('#search').dispatchEvent(new Event('input'))")
        assert page.evaluate("document.querySelectorAll('.environment-row').length === 1 && document.querySelector('.environment-note').textContent === 'Dedicated QA profile'")
        page.evaluate("document.querySelector('#search').value='';document.querySelector('#search').dispatchEvent(new Event('input'))")
        page.click('.environment-row [data-action="env-generate"]')
        page.evaluate("""[...document.querySelectorAll('#environment-target-list input')].slice(0, 2).forEach(input => input.click())""")
        page.wait("document.querySelectorAll('#environment-preview li').length === 2")
        page.evaluate("document.querySelector('#environment-generate-form').requestSubmit()")
        page.wait("!document.querySelector('#environment-generate-dialog').open && document.querySelector('#action-dialog').open")
        page.click('[data-close="action-dialog"]')
        team_launchers = list((root / "startWtByProxyBat").glob(f"*-{team_suffix}.bat"))
        assert len(team_launchers) == 2
        assert Path(team_home).is_dir()
        assert (root / "chain-new.json").read_bytes() == before
        assert page.evaluate("document.querySelector('.environment-row td:nth-child(3)').textContent === '2 \u4e2a IP \u00b7 2 \u4e2a BAT'")
        assert page.evaluate("""environmentScriptCounts([
            {target: {host: '2001:db8::2'}}, {target: {host: 'socks.example.test'}},
            {target: {host: '2001:db8::2'}},
        ]) === '1 \u4e2a IP \u00b7 1 \u4e2a\u57df\u540d \u00b7 3 \u4e2a BAT'""")
        page.click('.environment-row .environment-name')
        page.wait("!document.querySelector('#loading').open && window.qaOpenedFolders.at(-1) === document.querySelector('.environment-row .environment-name').dataset.id")
        page.click('.environment-row [data-action="env-scripts"]')
        assert page.evaluate("document.querySelectorAll('#environment-script-list article').length === 2")
        page.click('#environment-script-list [data-action="script-folder"]')
        assert page.evaluate("""window.qaScriptOperations.at(-1).operation === 'folder' &&
            window.qaScriptOperations.at(-1).file === document.querySelector('#environment-script-list .script-link').dataset.id""")
        page.click('[data-close="environment-scripts-dialog"]')
        page.click('[data-tab="nodes"]')
        assert page.evaluate("""(() => {
          const group = document.querySelector('.node-group');
          const team = [...group.querySelectorAll('.entry-environments')].find(cell => cell.textContent.includes('Browser Team'));
          const path = team?.querySelector('.environment-path');
          return !!team &&
            path?.dataset.tooltip === path.textContent && getComputedStyle(path).whiteSpace === 'nowrap' &&
            getComputedStyle(path).textOverflow === 'ellipsis' &&
            !group.querySelector('.node-identity').textContent.includes('Browser Team');
        })()""")
        for field, operation in (("terminal", "run"), ("editor", "edit")):
            if page.evaluate(f"!!state.scriptAppIcons.{field}"):
                page.wait(f"""(() => {{
                  const buttonIcon = document.querySelector('[data-script-app={field}] img');
                  const scriptIcon = document.querySelector('.node-group .entry-files [data-action=script-{operation}] img');
                  return buttonIcon?.naturalWidth > 0 && scriptIcon?.naturalWidth > 0 && buttonIcon.src === scriptIcon.src;
                }})()""")
        for operation in ("run", "edit", "folder"):
            page.click(f'.node-group .entry-files [data-action="script-{operation}"]')
            assert page.evaluate(f"""window.qaScriptOperations.at(-1).operation === '{operation}' &&
                window.qaScriptOperations.at(-1).file === document.querySelector('.node-group .entry-files .script-link').dataset.id""")
        apps = root / "Custom Applications"
        apps.mkdir()
        terminal, editor = (apps / name for name in ("wt.exe", "example editor.exe"))
        for app in (terminal, editor):
            app.touch()
        defaults = page.evaluate("request('agent-script', {operation: 'apps'}).then(result => result.defaults)")
        assert Path(defaults["editor"]).is_absolute() and Path(defaults["editor"]).name.lower() == "notepad.exe"
        assert not defaults["terminal"] or Path(defaults["terminal"]).is_absolute() and Path(defaults["terminal"]).name.lower() == "wt.exe"
        for field, custom, operation in (("terminal", terminal, "run"), ("editor", editor, "edit")):
            picker = f'[data-script-app="{field}"]'
            assert page.evaluate(f"document.querySelector({json.dumps(picker)}).dataset.tooltip || ''") == defaults[field]
            page.click(picker)
            page.wait(f"""document.querySelector('#script-apps-dialog').open &&
                document.querySelector('#script-apps-form').elements.field.value === '{field}'""")
            assert page.evaluate("document.querySelector('#script-app-path').value") == defaults[field]
            assert page.evaluate("document.activeElement.id === 'script-app-path'")
            page.evaluate("window.qaPickedApps = {}")
            page.click("#script-app-pick")
            page.wait("!document.querySelector('#loading').open")
            assert page.evaluate("document.querySelector('#script-app-path').value") == defaults[field]
            page.evaluate(f"window.qaPickedApps={json.dumps({field: str(custom)})}")
            page.click("#script-app-pick")
            page.wait(f"document.querySelector('#script-app-path').value === window.qaPickedApps.{field}")
            page.evaluate("document.querySelector('#script-apps-form').requestSubmit()")
            page.wait("!document.querySelector('#script-apps-dialog').open")
            assert page.evaluate(f"document.querySelector({json.dumps(picker)}).dataset.tooltip") == str(custom)
            assert page.evaluate(f"""document.querySelector('[data-script-app={field}] svg') &&
                !!document.querySelector('.node-group .entry-files [data-action=script-{operation}] svg')""")
        values = page.evaluate("request('agent-script', {operation: 'apps'}).then(result => result.values)")
        assert values == {"terminal": str(terminal), "editor": str(editor)}
        page.click('[data-script-app="editor"]')
        page.wait("document.querySelector('#script-apps-dialog').open")
        assert page.evaluate("document.querySelector('#script-app-path').value") == str(editor)
        page.click("#script-app-reset")
        assert page.evaluate("document.querySelector('#script-app-path').value") == defaults["editor"]
        page.evaluate("document.querySelector('#script-apps-form').requestSubmit()")
        page.wait("!document.querySelector('#script-apps-dialog').open")
        assert page.evaluate("document.querySelector('[data-script-app=editor]').dataset.tooltip") == defaults["editor"]
        values = page.evaluate("request('agent-script', {operation: 'apps'}).then(result => result.values)")
        assert values == {"terminal": str(terminal), "editor": ""}
        print("PASS BAT actions, terminal and editor icons, separate EXE settings and default restoration")
        page.click('[data-action="entry-agent"]')
        if enhanced_picker:
            environment_picker = '#agent-form select[name="environmentId"]'
            page.open_select(environment_picker)
            page.wait("""(() => {
              const select = document.querySelector('#agent-form').elements.environmentId;
              const choices = [...select.options].filter(option => option.value);
              return choices.length >= 4 && choices.every(option => {
                const logo = option.querySelector('img');
                return logo?.naturalWidth > 0 && logo.getBoundingClientRect().width > 0 && option.text.length > 0;
              });
            })()""")
            page.close_select(environment_picker)
            assert page.evaluate("document.querySelector('#agent-dialog').open")
        page.evaluate("""(() => {
          const select = document.querySelector('#agent-form').elements.environmentId;
          select.value = [...select.options].find(option => option.text.startsWith('Browser Team')).value;
          select.dispatchEvent(new Event('change'));
        })()""")
        page.wait(f"document.querySelector('#agent-script-preview').textContent.endsWith({json.dumps('-' + team_suffix + '-2.bat')})")
        page.evaluate("document.querySelector('#agent-form').requestSubmit()")
        page.wait("!document.querySelector('#agent-dialog').open && document.querySelector('#action-dialog').open")
        assert len(list((root / "startWtByProxyBat").glob(f"*-{team_suffix}-2.bat"))) == 1
        page.click('[data-close="action-dialog"]')
        print("PASS environment batch launchers and node dialog reuse one Agent directory")

        fixtures = root / "registration-fixtures"
        unrelated = fixtures / "not-an-agent"
        unrelated.mkdir(parents=True)
        detected_profile = fixtures / "registered-codex"
        detected_profile.mkdir()
        (detected_profile / "config.toml").write_text('cli_auth_credentials_store = "file"\n', encoding="utf-8")
        import_profile = fixtures / "imported-claude"
        import_profile.mkdir()
        (import_profile / "settings.json").write_text('{"forceLoginMethod":"claudeai"}', encoding="utf-8")
        encoded = base64.b64encode(str(import_profile).encode("utf-8")).decode("ascii")
        import_bat = fixtures / "profile.bat"
        import_bat.write_text(f'powershell -File "use-proxy-new.ps1" -AgentName claude -AgentHomeBase64 {encoded} -ExpectedExitIp invalid',
                              encoding="ascii")

        page.click('[data-tab="agentEnvironments"]')
        page.click("#agent-register")
        page.evaluate(f"window.qaPickPath={json.dumps(str(unrelated))}")
        page.click("#register-directory-pick")
        page.wait("document.querySelector('#register-environment-error').textContent && !document.querySelector('#loading').open")
        assert page.evaluate('document.querySelector("#environment-register-form button[type=submit]").disabled')
        page.evaluate(f"window.qaPickPath={json.dumps(str(detected_profile))}")
        page.click("#register-directory-pick")
        page.wait("document.querySelector('#register-agent-display').textContent.includes('Codex') && !document.querySelector('#register-detected').hidden && !document.querySelector('#loading').open")
        page.evaluate("document.querySelector('#environment-register-form').requestSubmit()")
        page.wait("!document.querySelector('#environment-register-dialog').open")

        page.click("#agent-register")
        page.evaluate(f"window.qaPickPath={json.dumps(str(import_bat))}")
        page.click("#register-bat-pick")
        page.wait("document.querySelector('#register-agent-display').textContent.includes('Claude') && !document.querySelector('#loading').open")
        page.evaluate("document.querySelector('#environment-register-form').requestSubmit()")
        page.wait("!document.querySelector('#environment-register-dialog').open && document.querySelector('.environment-row').textContent.includes('imported-claude')")
        page.click('.environment-row [data-action="env-scripts"]')
        assert page.evaluate("document.querySelectorAll('#environment-script-list article').length === 0")
        page.click('[data-close="environment-scripts-dialog"]')
        page.click('.environment-row [data-action="env-remove"]')
        assert page.evaluate("document.querySelector('#action-description').textContent.includes('imported-claude')")
        page.click("#action-cancel")
        assert page.evaluate("document.querySelector('.environment-row').textContent.includes('imported-claude')")
        page.click('.environment-row [data-action="env-remove"]')
        page.click("#action-confirm")
        page.wait("!document.querySelector('#action-dialog').open")
        assert import_bat.is_file() and (import_profile / "settings.json").is_file()
        assert not page.evaluate("document.querySelector('.environment-table').textContent.includes('imported-claude')")
        print("PASS invalid directory rejection, provider detection, BAT registration without IP, and record-only removal")

        page.evaluate("document.querySelector('#search').value='Browser Team';document.querySelector('#search').dispatchEvent(new Event('input'))")
        assert page.evaluate("document.querySelectorAll('.environment-row').length === 1")
        page.click('[data-tab="backups"]')
        assert page.evaluate("document.querySelector('#search').value === ''")
        page.evaluate("document.querySelector('#search').value='save-node';document.querySelector('#search').dispatchEvent(new Event('input'))")
        page.call("Page.reload", {"ignoreCache": True})
        page.wait("document.querySelector('[data-tab=backups]').matches('.active') && !document.querySelector('#loading').open")
        assert page.evaluate("location.hash === '#backups' && document.querySelector('#search').value === 'save-node'")
        page.evaluate("history.back()")
        page.wait("document.querySelector('[data-tab=agentEnvironments]').matches('.active')")
        assert page.evaluate("document.querySelector('#search').value === 'Browser Team' && document.querySelectorAll('.environment-row').length === 1")
        assert page.evaluate("document.querySelector('.environment-note').textContent === 'Dedicated QA profile'")
        page.evaluate("history.forward()")
        page.wait("document.querySelector('[data-tab=backups]').matches('.active')")
        assert page.evaluate("document.querySelector('#search').value === 'save-node'")
        print("PASS reload and browser history keep the selected page and its own search")

        page.evaluate("document.querySelector('#language').value='en';document.querySelector('#language').dispatchEvent(new Event('change'))")
        page.wait("document.title === 'Agent Environment Manager' && !document.querySelector('#loading').open")
        verify_project_links(page, app.get("/api/session")["version"])
        print("PASS English localization")
        page.evaluate("document.querySelector('#language').value='zh';document.querySelector('#language').dispatchEvent(new Event('change'))")
        page.wait("document.title === 'Agent\u73af\u5883\u7ba1\u7406\u5668' && !document.querySelector('#loading').open")
        page.click('[data-tab="nodes"]')
        page.call("Emulation.setDeviceMetricsOverride", {"width": 1480, "height": 900, "deviceScaleFactor": 1, "mobile": False})
        page.wait("window.innerWidth === 1480")
        for selected_tab in ("agentEnvironments", "nodes"):
            page.click(f'[data-tab="{selected_tab}"]')
            assert page.evaluate("""(() => {
              const y = selector => {
                const box = document.querySelector(selector).getBoundingClientRect();
                return box.y + box.height / 2;
              };
              return ['#search', '#result-count', '#panel-caption', '#add'].every(selector =>
                Math.abs(y(selector) - y('#panel-title')) < 5);
            })()"""), selected_tab
        assert page.evaluate("""(() => {
          const aligned = selector => {
            const boxes = [...document.querySelectorAll(selector)].map(el => el.getBoundingClientRect());
            return boxes.length > 1 && boxes.every(box => Math.abs(box.x - boxes[0].x) < 1 &&
              Math.abs(box.width - boxes[0].width) < 1);
          };
          const beside = (label, actions) => {
            const box = label.getBoundingClientRect();
            const controls = [...actions.querySelectorAll('button')].map(button => button.getBoundingClientRect());
            const gap = controls[0].left - box.right;
            const center = box.top + box.height / 2;
            return gap >= 0 && gap <= 6 &&
              controls.every(control => Math.abs(control.top + control.height / 2 - center) < 2);
          };
          return aligned('.entry-endpoints .protocol-name') &&
            [...document.querySelectorAll('.copyable-port')].every(row =>
              beside(row.querySelector('.port-value'), row.querySelector('.port-controls'))) &&
            [...document.querySelectorAll('.node-address-line:has(.node-controls)')].every(line =>
              beside(line.querySelector('.address, .node-variant-address'), line.querySelector('.node-controls')));
        })()""")
        page.call("Emulation.setDeviceMetricsOverride", {"width": 1480, "height": 400, "deviceScaleFactor": 1, "mobile": False})
        page.wait("window.innerHeight === 400")
        page.evaluate("""(() => {
          window.qaPending = state.status.pending;
          state.status.pending = true;
          render();
          window.scrollTo(0, document.documentElement.scrollHeight);
        })()""")
        page.wait("scrollY > 25 && Math.abs(document.querySelector('#pending').getBoundingClientRect().top - 8) < 2")
        assert page.evaluate("document.querySelector('#pending #apply') !== null")
        page.click("#apply")
        assert page.evaluate("document.querySelector('#action-dialog').open")
        page.click('[data-close="action-dialog"]')
        page.evaluate("state.status.pending = window.qaPending; render()")
        page.call("Emulation.setDeviceMetricsOverride", {"width": 1480, "height": 900, "deviceScaleFactor": 1, "mobile": False})
        print("PASS both list toolbars fit one row and pending banner keeps the apply confirmation reachable while scrolled")
        assert page.evaluate("""(() => {
          const name = document.querySelector('.entry-files .script-filename');
          return !!name && getComputedStyle(name).whiteSpace === 'nowrap' &&
            getComputedStyle(name).textOverflow === 'ellipsis' &&
            document.querySelector('.entry-files [data-action=entry-agent]').textContent.trim() === '';
        })()""")
        page.evaluate("document.querySelector('.entry-files:has(.script-link) [data-action=entry-agent]').focus()")
        page.call("Input.dispatchKeyEvent", {"type": "rawKeyDown", "key": "Tab", "code": "Tab", "windowsVirtualKeyCode": 9})
        page.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Tab", "code": "Tab", "windowsVirtualKeyCode": 9})
        assert page.evaluate("document.activeElement.matches('.entry-files .script-link:focus-visible')")
        path = page.evaluate("document.activeElement.dataset.id")
        page.wait(f"document.querySelector('.script-window-path')?.textContent === {json.dumps(str(root / path))}")
        assert (root / path).is_file()
        page.wait("window.qaAgentWindowEvents?.readyState === EventSource.OPEN")
        page.evaluate(f"""(() => {{
          const file = {json.dumps(path.replace(chr(92), '/'))};
          window.qaScriptWindows = [
            {{id: 'recent', file, started: 2000, title: 'Second terminal'}},
            {{id: 'earliest', file, started: 1000, title: 'First terminal'}},
            {{id: 'another', file: 'other.bat', started: 1000, title: 'Other script'}},
          ];
          window.qaPushScriptWindows = () => qaAgentWindowEvents.dispatchEvent(new MessageEvent('message', {{data: JSON.stringify(qaScriptWindows)}}));
          const fetchBeforeWindowFocus = window.fetch;
          window.fetch = (url, options) => {{
            if (url === '/api/agent-script' && options?.method === 'POST') {{
              const payload = JSON.parse(options.body);
              if (payload.operation === 'focus-window' || payload.operation === 'compose-window') {{
                window.qaWindowFocus = payload.id;
                window.qaRowBounds = payload.rowBounds;
                return Promise.resolve(new Response(JSON.stringify({{focused: true}})));
              }}
              if (payload.operation === 'run') {{
                window.qaNewWindow = payload.file;
                return Promise.resolve(new Response(JSON.stringify({{managed: true}})));
              }}
              if (payload.operation === 'close-window' || payload.operation === 'restore-window') {{
                window.qaWindowOperation = payload.operation;
                const row = qaScriptWindows.find(item => item.id === payload.id);
                row.closed = payload.operation === 'close-window';
                row.lastActive = !row.closed;
                row.foreground = false;
                row.cwd = 'C:/Demo';
                row.canEditArguments = true;
                qaPushScriptWindows();
                return Promise.resolve(new Response(JSON.stringify({{requested: true}})));
              }}
              if (payload.operation === 'get-window-arguments') {{
                return Promise.resolve(new Response(JSON.stringify({{arguments: window.qaSavedArguments || ''}})));
              }}
              if (payload.operation === 'save-window-arguments') {{
                window.qaSavedArguments = payload.arguments;
                qaScriptWindows.find(item => item.id === payload.id).arguments = payload.arguments;
                qaPushScriptWindows();
                return Promise.resolve(new Response(JSON.stringify({{saved: true}})));
              }}
              if (payload.operation === 'forget-window') {{
                window.qaForgotten = payload.id;
                window.qaScriptWindows = qaScriptWindows.filter(item => item.id !== payload.id);
                qaPushScriptWindows();
                return Promise.resolve(new Response(JSON.stringify({{removed: true}})));
              }}
              if (payload.operation === 'rename-window') {{
                qaScriptWindows.find(item => item.id === payload.id).alias = payload.alias;
                qaPushScriptWindows();
                return Promise.resolve(new Response(JSON.stringify({{alias: payload.alias}})));
              }}
            }}
            return fetchBeforeWindowFocus(url, options);
          }};
          qaPushScriptWindows();
        }})()""")
        assert page.evaluate("document.activeElement.closest('.script-launch').querySelector('.script-window-count:not([hidden])').textContent === '2'")
        assert page.evaluate("[...document.querySelectorAll('.script-window-label')].map(title => title.textContent).join(',') === 'Second terminal,First terminal'")
        page.call("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-reduced-motion", "value": "no-preference"}]})
        assert page.evaluate("""(() => {
          const row = document.querySelector('[data-window-record-id=earliest]');
          Object.assign(qaScriptWindows[1], {lastActive:true, foreground:true});
          qaPushScriptWindows();
          const sweep = () => row.getAnimations().find(animation => animation.animationName === 'script-window-foreground-sweep');
          const animation = sweep();
          const originalTitle = qaScriptWindows[1].title;
          qaScriptWindows[1].title = 'Live title update';
          qaPushScriptWindows();
          qaScriptWindows[1].title = originalTitle;
          qaPushScriptWindows();
          return animation?.effect.getTiming().iterations === Infinity && sweep() === animation &&
            row.hasAttribute('data-foreground-pulse') && row === document.querySelector('[data-window-record-id=earliest]');
        })()""")
        assert page.evaluate("document.querySelector('.script-window-row.is-active [aria-current=true]').dataset.windowId === 'earliest'")
        page.evaluate("qaScriptWindows[1].foreground = false; qaPushScriptWindows()")
        assert page.evaluate("""(() => {
          const label = document.querySelector('.is-recent .script-window-status');
          const style = getComputedStyle(label);
          return label.textContent === t('windowBackground') && style.backgroundColor === 'rgba(0, 0, 0, 0)' &&
            style.borderTopColor === style.color;
        })()""")
        assert page.evaluate("getComputedStyle(document.querySelector('.script-window-row.is-recent')).animationName === 'none'")
        page.call("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-reduced-motion", "value": "reduce"}]})
        page.evaluate("qaScriptWindows[1].foreground = true; qaPushScriptWindows()")
        assert page.evaluate("""(() => {
          const style = getComputedStyle(document.querySelector('.script-window-row.is-foreground'));
          return style.animationName === 'none' && style.backgroundImage === 'none' && style.transitionProperty === 'none' &&
            !document.querySelector('[data-foreground-pulse]');
        })()""")
        page.evaluate("qaScriptWindows[1].foreground = false; qaPushScriptWindows()")
        page.call("Emulation.setEmulatedMedia", {"features": []})
        page.evaluate("qaScriptWindows[1].lastActive = false; qaScriptWindows[0].lastActive = true; qaPushScriptWindows()")
        assert page.evaluate("document.querySelectorAll('.script-window-row.is-active').length === 1 && document.querySelector('.is-recent .script-window-status').textContent === t('windowBackground')")
        assert page.evaluate(f"document.querySelector('.script-windows-heading').textContent === {json.dumps(Path(path).name)}")
        page.evaluate("document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}))")
        assert page.evaluate("""(() => {
          const before = performance.getEntriesByType('resource').length;
          document.activeElement.dispatchEvent(new PointerEvent('pointerover', {bubbles: true, pointerType: 'mouse'}));
          return document.querySelector('.script-windows-list').textContent.includes('Second terminal') &&
            !!document.querySelector('.script-windows-popup') && performance.getEntriesByType('resource').length === before;
        })()""")
        assert page.evaluate("""(() => {
          const popup = document.querySelector('.script-windows-popup');
          const column = document.activeElement.closest('.entry-files');
          return popup.getBoundingClientRect().right < column.getBoundingClientRect().left &&
            [...document.querySelectorAll('.entry-files .script-link')].every(link => {
              const box = link.getBoundingClientRect();
              return box.right <= 0 || box.left >= innerWidth || box.bottom <= 0 || box.top >= innerHeight ||
                document.elementFromPoint((box.left + box.right) / 2, (box.top + box.bottom) / 2)?.closest('.script-link') === link;
            });
        })()""")
        assert page.evaluate("""(() => {
          const current = document.activeElement;
          const next = [...current.closest('.node-group').querySelectorAll('.entry-files .script-link')].find(link => link !== current);
          const hover = link => link.dispatchEvent(new PointerEvent('pointerover', {bubbles:true, pointerType:'mouse'}));
          if (!next) return false;
          hover(next);
          const switched = document.querySelector('.script-window-path').textContent === next.dataset.tooltip;
          hover(current);
          return switched && document.querySelector('.script-windows-list').textContent.includes('Second terminal');
        })()""")
        assert page.evaluate("!!document.querySelector('.script-windows-logo img.environment-logo')")
        page.click('[data-pin-window-panel]')
        assert page.evaluate("document.querySelector('.entry-files .script-window-count:not([hidden])').getAttribute('aria-pressed') === 'true'")
        page.evaluate("document.querySelector('.entry-files .script-launch:not(:has(.script-window-count:not([hidden]))) .script-link').dispatchEvent(new PointerEvent('pointerover', {bubbles:true, pointerType:'mouse'}))")
        assert page.evaluate("document.querySelector('.script-windows-list').textContent.includes('Second terminal')")
        page.click('#panel-title')
        assert page.evaluate("!!document.querySelector('[data-window-id=recent]')")
        page.click('[data-close-window-panel]')
        assert page.evaluate("!document.querySelector('[data-window-id=recent]')")
        page.click('.entry-files .script-window-count:not([hidden])')
        x, y = page.evaluate("""(() => {
          const box = document.querySelector('[data-window-id=earliest] strong').getBoundingClientRect();
          return [box.left + box.width / 2, box.top + box.height / 2];
        })()""")
        mouse = {"x": x, "y": y, "button": "left", "clickCount": 1}
        page.call("Input.dispatchMouseEvent", {"type": "mousePressed", **mouse})
        page.evaluate("qaScriptWindows[0].foreground = true; qaPushScriptWindows()")
        page.call("Input.dispatchMouseEvent", {"type": "mouseReleased", **mouse})
        page.wait("window.qaWindowFocus === 'earliest'", seconds=2)
        assert page.evaluate("qaRowBounds.length === 4 && qaRowBounds[2] > qaRowBounds[0] && qaRowBounds[3] > qaRowBounds[1]")
        page.wait("!!document.querySelector('.is-foreground [data-window-id=recent]')")
        page.evaluate("document.querySelector('[data-window-id=recent]').focus()")
        space = {"key": " ", "code": "Space", "windowsVirtualKeyCode": 32}
        page.call("Input.dispatchKeyEvent", {"type": "rawKeyDown", **space})
        page.evaluate("qaScriptWindows[0].foreground = false; qaPushScriptWindows()")
        page.call("Input.dispatchKeyEvent", {"type": "keyUp", **space})
        page.wait("window.qaWindowFocus === 'recent'", seconds=2)
        page.wait("!!document.querySelector('.is-recent [data-window-id=recent]')")
        points = page.evaluate("""(() => {
          const grip = document.querySelector('[data-order-window=earliest]').getBoundingClientRect();
          const above = document.querySelector('[data-window-record-id=recent]').getBoundingClientRect();
          return [{x: grip.left + grip.width / 2, y: grip.top + grip.height / 2},
                  {x: grip.left + grip.width / 2, y: above.top + 5}];
        })()""")
        start, end = points
        page.call("Input.setInterceptDrags", {"enabled": True})
        page.call("Input.dispatchMouseEvent", {"type": "mouseMoved", **start})
        page.call("Input.dispatchMouseEvent", {"type": "mousePressed", "button": "left", "buttons": 1, "clickCount": 1, **start})
        page.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "button": "left", "buttons": 1, **end})
        page.wait("!!document.querySelector('.script-window-row.is-dragging')", seconds=3)
        page.evaluate("qaScriptWindows[0].foreground = true; qaPushScriptWindows()")
        for phase in ("dragEnter", "dragOver", "drop"):
            page.call("Input.dispatchDragEvent", {"type": phase, "data": page.drag_data, **end})
        page.call("Input.dispatchMouseEvent", {"type": "mouseReleased", "button": "left", "clickCount": 1, **end})
        page.call("Input.setInterceptDrags", {"enabled": False})
        page.wait("document.querySelector('.script-window-row').dataset.windowRecordId === 'earliest'")
        page.evaluate("qaScriptWindows[0].foreground = false; qaPushScriptWindows()")
        assert page.evaluate("document.querySelector('.script-window-row').dataset.windowRecordId === 'earliest'")
        page.click('[data-rename-window=recent]')
        assert page.evaluate("document.activeElement.name === 'alias'")
        page.evaluate("document.activeElement.value='Discarded alias'")
        page.click('[data-cancel-window-alias]')
        assert not page.evaluate("document.querySelector('.script-windows-list').textContent.includes('Discarded alias')")
        page.click('[data-rename-window=recent]')
        page.evaluate("document.activeElement.value='Work session'; document.activeElement.form.requestSubmit()")
        page.wait("document.querySelector('.script-window-editor').classList.contains('hidden')")
        assert page.evaluate("""(() => {
          const title = document.querySelector('[data-window-id=recent] strong');
          const alias = document.querySelector('[data-window-id=recent] .script-window-alias');
          const aliasStyle = getComputedStyle(alias);
          return title.textContent === 'Second terminal' && alias.textContent === 'Work session' &&
            alias.getBoundingClientRect().left >= title.getBoundingClientRect().right &&
            Number(getComputedStyle(title).fontWeight) > Number(aliasStyle.fontWeight) &&
            aliasStyle.backgroundColor === 'rgba(0, 0, 0, 0)' && aliasStyle.boxShadow.includes(aliasStyle.color);
        })()""")
        page.evaluate("qaScriptWindows[0].title = 'Title changed'; qaScriptWindows.splice(1, 1); qaPushScriptWindows()")
        assert page.evaluate("document.querySelector('[data-window-id=recent] strong').textContent === 'Title changed' && document.querySelector('[data-window-id=recent] .script-window-alias').textContent === 'Work session' && !document.querySelector('[data-window-id=earliest]')")
        assert page.evaluate("[...document.querySelectorAll('.script-window-count:not([hidden])')].every(badge => badge.textContent === '1') && !!document.querySelector('.script-window-count:not([hidden])')")
        assert page.evaluate("document.querySelector('[data-new-window]').nextElementSibling.matches('[data-pin-window-panel]')")
        page.click("[data-new-window]")
        page.wait(f"window.qaNewWindow === {json.dumps(path)}")
        page.click("[data-terminate-window=recent]")
        assert page.evaluate("document.querySelector('#action-dialog').open && document.querySelector('#action-description').textContent.includes('Work session')")
        page.click("#action-cancel")
        assert page.evaluate("!window.qaWindowOperation && !document.querySelector('[data-window-record-id=recent]').classList.contains('is-closed')")
        assert page.evaluate("""(() => {
          const button = document.querySelector('[data-terminate-window=recent]');
          const panel = button.closest('.script-windows-popup');
          panel.style.zIndex = '900';
          button.dispatchEvent(new PointerEvent('pointerover', {bubbles: true, pointerType: 'mouse'}));
          const tooltip = document.querySelector('#tooltip:not([hidden])');
          const above = tooltip && Number(getComputedStyle(tooltip).zIndex) > Number(getComputedStyle(panel).zIndex);
          panel.style.removeProperty('z-index');
          return above && !button.textContent.trim() && !!button.querySelector('svg') && tooltip?.textContent === t('closeAgentWindow');
        })()""")
        page.click("[data-terminate-window=recent]")
        page.click("#action-confirm")
        page.wait("window.qaWindowOperation === 'close-window' && !!document.querySelector('.is-closed [data-open-window=recent]')")
        assert page.evaluate("""(() => {
          const button = document.querySelector('[data-open-window=recent]');
          button.dispatchEvent(new PointerEvent('pointerover', {bubbles: true, pointerType: 'mouse'}));
          const tooltip = document.querySelector('#tooltip:not([hidden])');
          return !button.textContent.trim() && !!button.querySelector('svg') && tooltip?.textContent === t('openAgentWindow');
        })()""")
        assert page.evaluate("document.querySelector('.script-window-count.has-history:not([hidden])').textContent === '0'")
        assert page.evaluate("document.querySelector('.is-closed .script-window-directory').textContent === 'C:/Demo'")
        page.evaluate("qaScriptWindows[0].agentCwd = 'C:/Demo/Project'; qaPushScriptWindows()")
        page.wait("""(() => {
          const row = document.querySelector('.is-closed');
          const directory = row.querySelector('.script-window-directory');
          const style = getComputedStyle(row);
          return directory.textContent === 'C:/Demo/Project' && directory.dataset.tooltip.includes('C:/Demo') &&
            style.borderTopColor !== style.borderBottomColor && style.boxShadow.includes('inset') &&
            getComputedStyle(row.querySelector('.script-window-status')).backgroundColor !== 'rgb(255, 255, 255)';
        })()""")
        page.click(".is-closed .script-window-info")
        assert page.evaluate("window.qaWindowOperation === 'close-window' && !document.querySelector('.is-closed [data-window-id]')")
        page.click("[data-edit-window-args=recent]")
        page.wait("document.activeElement.name === 'alias' && document.activeElement.maxLength === 4096")
        templates = {
            "codex": "resume UUID --dangerously-bypass-approvals-and-sandbox --dangerously-bypass-hook-trust",
            "claude": "--resume UUID --dangerously-skip-permissions",
            "antigravity": "--resume UUID --dangerously-skip-permissions",
        }
        assert page.evaluate("WINDOW_ARGUMENT_TEMPLATES") == templates
        agent = page.evaluate(f"""[...document.querySelectorAll('[data-terminal-script]')]
          .find(button => scriptWindowKey(button.dataset.id) === scriptWindowKey({json.dumps(path)})).dataset.agent""")
        template = templates.get(agent, "")
        assert page.evaluate("document.activeElement.value") == template
        if template:
            assert page.evaluate("document.activeElement.value.slice(document.activeElement.selectionStart, document.activeElement.selectionEnd)") == "UUID"
            page.evaluate("document.activeElement.form.requestSubmit()")
            assert page.evaluate("document.querySelector('.script-window-editor .form-error').textContent === t('agentWindowReplaceUUID') && !window.qaSavedArguments")
        saved_args = (template or "resume UUID").replace("UUID", "b813b287-d907-4223-a8e0-5976d9158363")
        page.evaluate(f"document.activeElement.value={json.dumps(saved_args)}; document.activeElement.form.requestSubmit()")
        page.wait("document.querySelector('.script-window-editor').classList.contains('hidden') && qaScriptWindows[0].arguments")
        page.click("[data-edit-window-args=recent]")
        page.wait(f"document.activeElement.value === {json.dumps(saved_args)}")
        page.click("[data-cancel-window-alias]")
        assert page.evaluate("""(() => {
          const row = document.querySelector('[data-window-record-id=recent]');
          const title = row.querySelector('strong');
          const dir = row.querySelector('.script-window-directory');
          const args = row.querySelector('.script-window-arguments');
          const status = row.querySelector('.script-window-status');
          const open = row.querySelector('[data-open-window]');
          const buttons = row.querySelector('.script-window-buttons').getBoundingClientRect();
          const argsBox = args.getBoundingClientRect();
          return !row.querySelector('time') && title.getBoundingClientRect().top < dir.getBoundingClientRect().top &&
            dir.getBoundingClientRect().right <= buttons.left && argsBox.top >= buttons.bottom &&
            argsBox.right >= buttons.right - 1 && argsBox.right <= row.getBoundingClientRect().right &&
            args.textContent === qaSavedArguments && status.textContent === t('windowClosed') &&
            status.getBoundingClientRect().bottom <= open.getBoundingClientRect().top;
        })()""")
        page.click("[data-open-window=recent]")
        page.wait("window.qaWindowOperation === 'restore-window' && !!document.querySelector('[data-window-id=recent]')")
        page.evaluate("qaScriptWindows.push({...qaScriptWindows[0], id:'disposable', closed:true}); qaPushScriptWindows()")
        page.click('[data-forget-window=disposable]')
        page.click("#action-cancel")
        assert page.evaluate("!window.qaForgotten && !!document.querySelector('[data-window-record-id=disposable]')")
        page.click('[data-forget-window=disposable]')
        page.click("#action-confirm")
        page.wait("window.qaForgotten === 'disposable' && !document.querySelector('[data-window-record-id=disposable]')")
        point = page.evaluate(f"""(() => {{
          const next = [...document.querySelectorAll('.entry-files [data-terminal-script]')].find(item =>
            item.dataset.id !== {json.dumps(path)} && item.getBoundingClientRect().bottom < innerHeight);
          qaScriptWindows.push({{id: 'drag-panel', file: next.dataset.id, started: 3000, title: 'Drag target'}});
          qaPushScriptWindows();
          next.dispatchEvent(new PointerEvent('pointerover', {{bubbles: true, pointerType: 'mouse'}}));
          const panel = document.querySelector('[data-window-id=drag-panel]').closest('.script-windows-popup');
          const box = panel.querySelector('.script-windows-header').getBoundingClientRect();
          return {{x: box.left + 50, y: box.top + 16, fromLeft: panel.getBoundingClientRect().left}};
        }})()""")
        start = {"x": point["x"], "y": point["y"]}
        end = {"x": max(40, start["x"] - 515), "y": max(35, start["y"] - 70)}
        page.call("Input.dispatchMouseEvent", {"type": "mouseMoved", **start})
        page.call("Input.dispatchMouseEvent", {"type": "mousePressed", "button": "left", "buttons": 1, "clickCount": 1, **start})
        page.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "button": "left", "buttons": 1, **end})
        page.call("Input.dispatchMouseEvent", {"type": "mouseReleased", "button": "left", "clickCount": 1, **end})
        assert page.evaluate(f"""(() => {{
          const panel = document.querySelector('[data-window-id=drag-panel]').closest('.script-windows-popup');
          const style = getComputedStyle(panel);
          const title = panel.querySelector('.script-windows-heading');
          const titleStyle = getComputedStyle(title);
          return panel.querySelector('[data-pin-window-panel]').getAttribute('aria-pressed') === 'true' &&
            style.borderRadius === '0px' && style.backdropFilter === 'none' &&
            style.backgroundColor.startsWith('rgb(') && style.boxShadow !== 'none' &&
            titleStyle.whiteSpace === 'nowrap' && titleStyle.textOverflow === 'ellipsis' &&
            panel.getAttribute('aria-label') === title.textContent &&
            panel.getBoundingClientRect().left < {point['fromLeft']} - 20;
        }})()""")
        page.evaluate("renderTable()")
        assert page.evaluate("document.querySelectorAll('.script-windows-popup').length === 2 && JSON.parse(sessionStorage.getItem(`proxy-manager-window-panels:${state.configPath}`)).length === 2")
        page.evaluate("window.qaPanelLayout = sessionStorage.getItem(`proxy-manager-window-panels:${state.configPath}`)")
        page.click('.script-windows-popup:has([data-window-id=drag-panel]) [data-close-window-panel]')
        assert page.evaluate("!!document.querySelector('[data-window-id=recent]') && !document.querySelector('[data-window-id=drag-panel]')")
        page.evaluate("qaScriptWindows = []; qaPushScriptWindows()")
        assert page.evaluate("!document.querySelector('.script-windows-list button, .script-window-count:not([hidden])') && !!document.querySelector('.script-windows-popup')")
        page.evaluate(f"qaScriptWindows = [{{id: 'mobile', file: {json.dumps(path)}, title: 'Mobile terminal', started: 1000}}]; qaPushScriptWindows()")
        page.click('[data-close-window-panel]')
        print("PASS live window titles, per-BAT grouping, focus and close updates while the popup is open")
        print("PASS launchers stay on one line with the absolute path available on focus")
        page.call("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844, "deviceScaleFactor": 1, "mobile": True})
        page.wait("window.innerWidth === 390")
        page.evaluate("document.querySelector('.entry-files .script-window-count:not([hidden])').dispatchEvent(new PointerEvent('pointerover', {bubbles: true, pointerType: 'mouse'}))")
        assert page.evaluate("!document.querySelector('.script-windows-popup')")
        page.click('.entry-files .script-window-count:not([hidden])')
        assert page.evaluate("document.querySelector('.script-windows-popup.is-bottom .script-windows-list').textContent.includes('Mobile terminal')")
        page.evaluate("document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles:true}))")
        assert page.evaluate("!document.querySelector('.script-windows-popup')")
        page.evaluate("qaScriptWindows = []; qaPushScriptWindows()")
        assert page.evaluate(r"""(() => {
          const name = document.querySelector('.entry-files .script-filename');
          const original = name.textContent;
          name.textContent = original.replace(/\.bat$/, '-long-profile-name'.repeat(7) + '.bat');
          const panel = document.querySelector('#table-container');
          const fits = panel.scrollWidth <= panel.clientWidth && name.scrollWidth > name.clientWidth;
          name.textContent = original;
          return fits;
        })()""")
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        assert page.evaluate("""(() => {
          const panel = document.querySelector('#table-container');
          return panel.scrollWidth <= panel.clientWidth &&
            getComputedStyle(document.querySelector('.node-group')).display === 'block';
        })()""")
        print("PASS mobile layout has no page overflow")
        page.call("Emulation.clearDeviceMetricsOverride")
        assert page.evaluate("""(() => {
          const row = document.querySelector('.node-row');
          const identity = getComputedStyle(row.querySelector('.node-identity'));
          return identity.borderRightStyle === 'none' &&
            identity.backgroundColor === getComputedStyle(row.querySelector('.entry-endpoints')).backgroundColor;
        })()""")
        page.evaluate("""(() => {
          const fetchOriginal = window.fetch.bind(window);
          const regular = {id: 'ExampleBrowser.URL', name: 'Example Browser'};
          const empty = {id: 'ProxyDesk.NullBrowser.URL', name: 'Proxy Desk NullBrowser'};
          const unknown = {id: '', name: ''};
          const knownStates = {
            normal: [regular, regular], active: [empty, empty],
            partial: [regular, empty], incomplete: [unknown, empty],
          };
          window.qaBrowserState = 'normal';
          window.qaBrowserOps = [];
          window.fetch = (url, options) => {
            if (url !== '/api/null-browser') return fetchOriginal(url, options);
            const {operation} = JSON.parse(options.body);
            window.qaBrowserOps.push(operation);
            const [http, https] = knownStates[window.qaBrowserState];
            const current = {http, https};
            const active = Object.keys(current).filter(protocol => current[protocol] === empty);
            const icons = Object.fromEntries(Object.keys(current).filter(protocol => current[protocol] === regular)
              .map(protocol => [protocol, window.qaSampleIcon]));
            return Promise.resolve(new Response(JSON.stringify({current, active, restored: false, icons,
              logging: true, saved: {http: regular, https: regular}, missing: []})));
          };
          window.dispatchEvent(new Event('focus'));
        })()""")
        sample_icon = base64.b64encode((Path(__file__).resolve().parent / "static/img/codex.png").read_bytes()).decode()
        page.evaluate(f"window.qaSampleIcon = {json.dumps(sample_icon)}; window.dispatchEvent(new Event('focus'))")
        page.wait("document.querySelector('#browser-status').textContent === 'HTTP / HTTPS · Example Browser'")
        page.wait("""(() => {
          const marks = document.querySelector('#browser-marks');
          const image = marks.querySelector('img');
          return marks.children.length === 1 && image?.complete && image.naturalWidth > 0;
        })()""")
        assert page.evaluate("document.querySelector('#browser-toggle').textContent === t('browserEnable')")
        assert page.evaluate("!document.querySelector('.browser-tools input[type=checkbox]')")
        assert page.evaluate("""(() => {
          const toggle = document.querySelector('#browser-toggle');
          const log = document.querySelector('[data-browser-action=open-log]');
          return toggle.classList.contains('primary') && toggle.offsetHeight > log.offsetHeight;
        })()""")
        inactive_background = page.evaluate("getComputedStyle(document.querySelector('#browser-toggle')).backgroundColor")
        page.click("#browser-toggle")
        page.wait("document.querySelector('#action-dialog').open")
        assert page.evaluate("window.qaBrowserOps.at(-1) === 'enable'")
        page.click('[data-close="action-dialog"]')
        page.evaluate("window.qaBrowserState = 'active'")
        page.click("#browser-toggle")
        page.wait("document.querySelector('.browser-tools').dataset.browserState === 'active' && !document.querySelector('#loading').open")
        assert page.evaluate("window.qaBrowserOps.at(-1) === 'status' && !document.querySelector('#action-dialog').open")
        assert page.evaluate("getComputedStyle(document.querySelector('#browser-toggle')).backgroundColor") != inactive_background
        assert page.evaluate("document.querySelector('#browser-state').textContent === t('browserActive')")
        assert page.evaluate("document.querySelector('#browser-marks').children.length === 1 && !!document.querySelector('#browser-marks .browser-mark-block svg')")
        assert page.evaluate("document.querySelector('#browser-toggle').textContent === t('browserRestore')")
        page.click("#browser-toggle")
        page.wait("document.querySelector('#action-dialog').open")
        assert page.evaluate("window.qaBrowserOps.at(-1) === 'restore'")
        page.click('[data-close="action-dialog"]')
        page.evaluate("window.qaBrowserState = 'partial'; window.dispatchEvent(new Event('focus'))")
        page.wait("document.querySelector('#browser-state').textContent === t('browserPartlyActive')")
        assert page.evaluate("document.querySelector('#browser-status').textContent.startsWith('HTTP · Example Browser  |  HTTPS · ')")
        assert page.evaluate("document.querySelector('#browser-marks > img + .browser-mark-block') !== null")
        assert page.evaluate("document.querySelector('#browser-toggle').textContent === t('browserRestore')")
        page.evaluate("window.qaBrowserState = 'incomplete'; window.dispatchEvent(new Event('focus'))")
        page.wait("document.querySelector('#browser-state').textContent === t('browserActiveUnconfirmed')")
        assert page.evaluate("document.querySelector('#browser-toggle').disabled")
        print("PASS highlighted browser states and one context-aware toggle with fresh status verification")
        screenshot = page.call("Page.captureScreenshot", {"format": "png"})
        image_path = root / "manager-preview.png"
        image_path.write_bytes(base64.b64decode(screenshot["data"]))
        delete = '.entry-files [data-action="script-delete"][data-id*="-Codex"]'
        relative = page.evaluate(f"document.querySelector({json.dumps(delete)}).dataset.id")
        script = root / relative
        original = script.read_bytes()
        profile = Path(base64.b64decode(re.search(rb"-AgentHomeBase64 (\S+)", original)[1]).decode("utf-8"))
        config = (root / "chain-new.json").read_bytes()
        page.click(delete)
        assert page.evaluate(f"document.querySelector('#action-description').textContent.includes({json.dumps(str(script))})")
        page.click("#action-cancel")
        assert script.read_bytes() == original
        page.click(delete)
        page.click("#action-confirm")
        page.wait("!document.querySelector('#loading').open && !document.querySelector('#action-dialog').open")
        assert not script.exists() and profile.is_dir()
        assert (root / "chain-new.json").read_bytes() == config
        assert page.evaluate(f"![...document.querySelectorAll('[data-action=script-run]')].some(button => button.dataset.id === {json.dumps(relative)})")
        print("PASS launcher delete preview, cancel, file and record removal, profile preservation")
        page.evaluate("sessionStorage.setItem(`proxy-manager-window-panels:${state.configPath}`, qaPanelLayout)")
        page.call("Page.reload", {"ignoreCache": True})
        page.wait("document.querySelectorAll('.script-windows-popup [data-pin-window-panel][aria-pressed=true]').length === 2 && !document.querySelector('#loading').open")
        for other in ("agentEnvironments", "wtHistory", "backups"):
            page.click(f'[data-tab="{other}"]')
            assert page.evaluate("!document.querySelector('.script-windows-popup')")
        page.click('[data-tab="nodes"]')
        assert page.evaluate("document.querySelectorAll('.script-windows-popup').length === 2")
        page.click('[data-close-window-panel]')
        assert page.evaluate("document.querySelectorAll('.script-windows-popup').length === 1 && JSON.parse(sessionStorage.getItem(`proxy-manager-window-panels:${state.configPath}`)).length === 1")
        page.click('[data-close-window-panel]')
        assert page.evaluate("!document.querySelector('.script-windows-popup') && JSON.parse(sessionStorage.getItem(`proxy-manager-window-panels:${state.configPath}`)).length === 0")
        print("PASS pinned panels restore after reload and close independently")
        assert not page.errors, page.errors
        print("PASS no browser runtime errors")
        print(f"SCREENSHOT {image_path}")
    finally:
        page.ws.close()
        if created:
            connection.call("Target.closeTarget", {"targetId": target["id"]})
        connection.ws.close()


if __name__ == "__main__":
    main()
