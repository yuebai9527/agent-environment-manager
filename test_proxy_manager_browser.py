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


def verify_taskbar_status(page):
    assert page.evaluate("""(async () => {
      const rows = ["confirmed", "legacy", "cancelled", "closed", "rolled", "old"].map(id =>
        ({id, agent:"codex", workState:"working"}));
      let finished = false;
      const events = [];
      const tracker = terminalReplyTracker(async (op, {id, statusOnly}) => {
        if (op !== "previous-prompt" || !statusOnly) return {};
        if (id === "legacy") return {key:"turn", answer:finished ? "OK" : ""};
        if (id === "old") return {key:"old", answer:"old"};
        if (id === "rolled") return finished ? {key:"old", answer:"old"} : {key:"turn"};
        return {outcome:!finished ? null : id === "cancelled" ? "idle" : "done"};
      }, id => events.push(id));
      try {
        tracker.sync(rows);
        finished = true;
        rows.forEach(r => r.workState = "");
        tracker.sync(rows);
        rows[3].closed = true;
        tracker.sync(rows);
        await new Promise(resolve => setTimeout(resolve, 650));
        tracker.sync(rows);
        return events.sort().join() === "confirmed,legacy" && taskbarCounts(rows).unread === 2;
      } finally { tracker.sync([]); }
    })()""")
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
          paint([{title:"[ ! ] Action Required | codex"}, replied]) === alert &&
          paint([{title:"[ . ] Action Required | codex"}, replied]) === alert &&
          paint([{title:"codex | Action Required"}]) === idle &&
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


def verify_terminal_composition(page):
    # Chromium pans the focused textarea into view. Only the IME layer should
    # move, even when a scaled watermark extends well beyond a split pane.
    page.evaluate("""(() => {
      const size = document.querySelector('#term-watermark-size');
      size.value = '260';
      size.dispatchEvent(new Event('input', {bubbles:true}));
      document.querySelector('#term-tabs button').click();
      window.qaScreen = document.querySelector('.term-box.selected .term-screen');
      window.qaGrid = qaScreen.querySelector('.xterm-screen');
      window.qaGridOrigin = qaGrid.getBoundingClientRect();
      qaScreen.querySelector('textarea').focus();
      qaPtyInputs.length = 0;
    })()""")
    stable = """qaScreen.scrollLeft === 0 && qaScreen.scrollTop === 0 &&
        qaGrid.getBoundingClientRect().x === qaGridOrigin.x && qaGrid.getBoundingClientRect().y === qaGridOrigin.y"""
    text = "长中文输入测试" * 24
    for value in (text, "", text):
        page.call("Input.imeSetComposition", {"text":value, "selectionStart":len(value), "selectionEnd":len(value)})
        if value:
            page.wait("""(() => {
              const view = qaScreen.querySelector('.composition-view.active');
              return view && view.offsetWidth > qaGrid.clientWidth &&
                Math.abs(view.getBoundingClientRect().right - qaGridOrigin.right) <= 2;
            })()""", seconds=3)
        else:
            page.wait("!qaScreen.querySelector('.composition-view.active')", seconds=3)
        assert page.evaluate(stable)
    page.call("Input.insertText", {"text":text})
    page.wait("qaPtyInputs.length>0 && !qaScreen.querySelector('.composition-view.active')", seconds=3)
    assert page.evaluate(stable)
    assert page.evaluate("qaPtyInputs.join('')") == text
    assert page.evaluate("""getComputedStyle(qaScreen.querySelector('.xterm-viewport')).overflowY === 'clip' &&
        !!qaScreen.querySelector('.xterm-scrollable-element .scrollbar.vertical')""")
    print("PASS long IME composition, cancellation, single commit, stable pane and no empty scrollbar")


def verify_terminal_identity_and_links(page):
    page.evaluate("""(() => {
        const entry = state.entries.find(e=>e.launchKey);
        const env = state.agentEnvironments.find(e=>e.agent==='codex');
        const sessions = ['🚀','🦊'].map((emoji,i) => ({
          id:String(i+1).repeat(32), recordId:String(i+5).repeat(32), cols:60, rows:20,
          file:'startWtByProxyBat/desk-'+entry.launchKey+'-'+env.id, agent:'codex',
          title:'demo '+i, alias:'Pane '+i, emoji, workState:'', closed:false
        }));
        window.qaPtySizes = [];
        window.qaPtyBlocks = [];
        window.qaPtyInputs = [];
        const original = window.fetch;
        window.fetch = (url, options) => {
          if (url !== '/api/terminal') return original(url, options);
          const data = JSON.parse(options.body), op = data.operation;
          if (op==='resize') qaPtySizes.push([data.id,data.cols,data.rows]);
          if (op==='input') qaPtyInputs.push(data.data);
          return Promise.resolve(new Response(JSON.stringify(
            op==='poll' ? {version:1, sessions, blocks:qaPtyBlocks.splice(0), mixedHosts:true} : {})));
        };
    })()""")
    page.click('[data-tab="terminals"]')
    page.wait("document.querySelectorAll('#term-tabs button').length===2")
    page.click('.term-layouts [data-term="columns"]')
    page.wait("document.querySelectorAll('.term-box[data-id]').length===2")
    assert page.evaluate("""(() => {
      const panes = document.querySelector('#term-panes');
      return document.querySelector('#term-watermark-opacity').valueAsNumber === 16 &&
        document.querySelector('#term-switch-cue').checked &&
        [...panes.querySelectorAll('.term-box[data-id]')].every(box => {
          const stamp = box.querySelector('.term-watermark');
          const viewport = box.querySelector('.xterm-viewport');
          return stamp.offsetWidth > 0 && stamp.getAttribute('aria-hidden') === 'true' &&
            getComputedStyle(stamp).pointerEvents === 'none' &&
            getComputedStyle(viewport).backgroundColor === 'rgba(0, 0, 0, 0)' &&
            stamp.querySelector('strong').textContent === box.querySelector('.term-caption').textContent &&
            stamp.querySelector('.term-portrait').textContent === box.querySelector('.term-bar .term-portrait').textContent;
        });
    })()""")
    assert page.evaluate("""(() => {
      const target = document.querySelector('#term-tabs button[aria-pressed=false]');
      target.click();
      const pane = document.querySelector('.term-box.selected');
      const cue = pane.querySelector('.term-switch-cue');
      if (!cue || document.querySelectorAll('.term-switch-cue').length!==1) return false;
      const a = pane.getBoundingClientRect(), b = cue.firstElementChild.getBoundingClientRect();
      const caption = pane.querySelector('.term-caption').textContent;
      return Math.abs(a.x+a.width/2-b.x-b.width/2)<1 && Math.abs(a.y+a.height/2-b.y-b.height/2)<1 &&
        getComputedStyle(cue).pointerEvents==='none' && cue.querySelector('strong').textContent===caption &&
        pane.querySelector('.term-environment') && pane.querySelector('.term-node-address') &&
        pane.querySelector('.term-screen').getBoundingClientRect().bottom<=pane.querySelector('.term-bar').getBoundingClientRect().top &&
        pane.contains(document.activeElement);
    })()""")
    page.evaluate("document.activeElement.dispatchEvent(new CompositionEvent('compositionstart',{bubbles:true}))")
    page.wait("!document.querySelector('.term-switch-cue')", seconds=1)
    assert page.evaluate("""(() => {
      const panes = document.querySelector('#term-panes');
      const screens = [...panes.querySelectorAll('.xterm')];
      const toggle = document.querySelector('#term-switch-cue');
      const size = document.querySelector('#term-watermark-size');
      const sizesMatch = pct => size.valueAsNumber === pct && [...panes.querySelectorAll('.term-watermark')]
        .every(mark => Math.abs(Number(getComputedStyle(mark).scale) - pct/100) < .001);
      if (size.min || size.max || !sizesMatch(100)) return false;
      size.parentElement.querySelector('[data-icon=plus]').click();
      if (!sizesMatch(110)) return false;
      size.value = '1050';
      size.dispatchEvent(new Event('input', {bubbles:true}));
      size.parentElement.querySelector('[data-icon=minus]').click();
      if (!sizesMatch(1040)) return false;
      size.dispatchEvent(new MouseEvent('dblclick'));
      if (!sizesMatch(100)) return false;
      size.value = '125';
      size.dispatchEvent(new Event('input', {bubbles:true}));
      const input = document.querySelector('#term-watermark-opacity');
      const [minus,plus] = input.parentElement.querySelectorAll('button');
      const level = value => {
        input.value = value;
        input.dispatchEvent(new Event('input', {bubbles:true}));
      };
      const changePane = () => document.querySelector('#term-tabs button[aria-pressed=false]').click();
      const opacity = (avatar, title) => [...panes.querySelectorAll('.term-watermark')].every(mark =>
        +getComputedStyle(mark.querySelector('.term-portrait')).opacity === avatar &&
        +getComputedStyle(mark.querySelector('strong')).opacity === title);
      if (!opacity(.16,.21)) return false;
      plus.click();
      if (input.valueAsNumber !== 17) return false;
      minus.click();
      if (!opacity(.16,.21)) return false;
      level(110);
      if (input.valueAsNumber !== 100 || !plus.disabled || !opacity(1,1)) return false;
      level(8);
      if (!opacity(.08,.105)) return false;
      toggle.click();
      changePane();
      const saved = JSON.parse(localStorage.getItem('terminal-desk:'+state.configPath));
      if (document.querySelector('.term-switch-cue') || saved.switchCue !== false || saved.watermarkOpacity !== 8 ||
          saved.watermarkSize !== 125 || !sizesMatch(125)) return false;
      level(-1);
      if (input.valueAsNumber !== 0 || !minus.disabled) return false;
      toggle.click();
      changePane();
      if (!document.querySelector('.term-switch-cue') || panes.querySelector('.term-watermark').offsetWidth) return false;
      toggle.click();
      if (document.querySelector('.term-switch-cue')) return false;
      input.dispatchEvent(new MouseEvent('dblclick'));
      toggle.click();
      return screens.every(screen=>screen.isConnected) && opacity(.16,.21) && sizesMatch(125);
    })()""")
    # Without WebGL, explicit ANSI colors must still paint over the watermark.
    assert page.evaluate(r"""(async () => {
      const host = document.body.appendChild(document.createElement('div'));
      const term = new Terminal({cols:12, rows:2, allowTransparency:true, theme:{background:'#0c0c0c00'}});
      try {
        term.open(host);
        await new Promise(done=>term.write('\x1b[38;2;74;148;222;48;2;42;42;42mA\x1b[0m',done));
        await new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)));
        const cell = host.querySelector('.xterm-rows span');
        return cell && getComputedStyle(cell).color === 'rgb(74, 148, 222)' &&
          getComputedStyle(cell).backgroundColor === 'rgb(42, 42, 42)';
      } finally { term.dispose(); host.remove(); }
    })()""")
    assert page.evaluate(r"""(async () => {
      const term = new Terminal({cols:20,rows:10,allowProposedApi:true});
      try {
        await new Promise(done=>term.write('中文 [查看](D:/demo/pty test/index.html)',done));
        term.resize(30,10);
        const first = terminalLineLinks(term,1,{})[0], next = terminalLineLinks(term,2,{})[0];
        return first.text==='D:/demo/pty test/index.html' && first.text===next.text &&
          first.range.start.x===6 && first.range.end.y===2 &&
          terminalLinkTarget('file:///C:/test%20folder/pic.png').path==='C:/test folder/pic.png' &&
          terminalTextLinks('查看 https://example.org/test。')[0].raw==='https://example.org/test' &&
          !terminalLinkTarget('javascript:alert(1)') && !terminalLinkTarget('file://host/share/a.txt');
      } finally {term.dispose();}
    })()""")
    assert page.evaluate(r"""(async () => {
      const term = new Terminal({cols:80,rows:24,allowProposedApi:true});
      const write = text => new Promise(done=>term.write(text,done));
      try {
        await write('\x1b[?1049h\x1b[?2004h\x1b[24;4H? for shortcuts\x1b[21;3H');
        if (!incompleteCodexPrompt(term)) return false;
        await write('\x1b[21;1H› draft');
        if (incompleteCodexPrompt(term)) return false;
        await write('\x1b[?1049l\x1b[24;4H? for shortcuts\x1b[21;3H');
        return !incompleteCodexPrompt(term);
      } finally {term.dispose();}
    })()""")
    # Both panes must exceed the renderer's minimum width of 20 columns.
    page.call("Emulation.setDeviceMetricsOverride", {"width": 1480, "height": 900, "deviceScaleFactor": 1, "mobile": False})
    page.wait("new Set(qaPtySizes.map(s=>s[0])).size===2", seconds=5)
    assert page.evaluate("""(() => {
      const rail = document.querySelector('#term-rail-resize');
      const left = selector => document.querySelector(selector).getBoundingClientRect().left;
      const aligned = () => left('#term-tabs') === left('#term-panes');
      const start = left('#term-tabs');
      if (!aligned()) return false;
      rail.dispatchEvent(new KeyboardEvent('keydown', {key:'ArrowRight'}));
      const moved = aligned() && left('#term-tabs') > start;
      rail.dispatchEvent(new KeyboardEvent('keydown', {key:'Home'}));
      return moved && aligned();
    })()""")
    verify_terminal_composition(page)
    page.evaluate(r"""(() => {
      const id = '1'.repeat(32);
      window.qaOriginalSize = qaPtySizes.filter(s=>s[0]===id).at(-1);
      qaPtySizes.length = 0;
      qaPtyBlocks.push({id, cursor:91, reset:true, more:false, modePrefix:'\x1b[?1049h', text:'partial'});
    })()""")
    page.wait("qaPtySizes.length >= 2", seconds=4)
    assert page.evaluate("""(() => {
      const [id,cols,rows] = qaOriginalSize;
      return JSON.stringify(qaPtySizes) === JSON.stringify([[id,cols,rows-1],[id,cols,rows]]);
    })()""")
    page.click('[data-tab="nodes"]')
    print("PASS clipped Codex prompt detection and targeted terminal repaint after a replay gap")
    print("PASS pane watermarks, independent switch cue, typing dismissal and wrapped terminal links")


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
          window.qaTestResponse = async (id, result) => {
            const at = Date.now();
            const record = {at, startedAt:at, configRevision:state.configRevision, result};
            const response = await request('node-display', {operation:'import', tests:{[id]:record}});
            return new Response(JSON.stringify(response));
          };
          window.EventSource = class extends AgentWindowEvents {
            constructor(url) {
              super(url);
              if (url.startsWith('/api/agent-windows?')) window.qaAgentWindowEvents = this;
            }
          };
        """})
        page.call("Emulation.setDeviceMetricsOverride", {"width": 1360, "height": 900, "deviceScaleFactor": 1, "mobile": False})
        page.call("Page.reload", {"ignoreCache": True})
        page.wait("document.body?.dataset.page==='terminals' && !!state && !document.querySelector('#loading').open")
        page.click('[data-tab=nodes]')
        page.wait("!!document.querySelector('.node-group')")
        assert page.evaluate("document.querySelectorAll('.node-group').length") == 3
        verify_taskbar_status(page)
        verify_message_history(page, root)
        assert page.evaluate("[...document.querySelectorAll('.node-number')].map(number => number.textContent).join(',') === '03,02,01'")
        assert page.evaluate("document.querySelector('.copyable-port code').textContent.startsWith('127.0.0.1:')")
        assert page.evaluate("""(() => {
          const header = document.querySelector('.workspace-header');
          const title = header.querySelector('h1').getBoundingClientRect();
          const browser = document.querySelector(".browser-tools").getBoundingClientRect();
          const actions = header.querySelector('.header-actions').getBoundingClientRect();
          return !browser.width && title.right <= actions.left;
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
        page.wait("!savingNodeOrder")
        assert page.evaluate(node_order) == [dragged[2], dragged[0]]
        assert page.evaluate("document.activeElement.closest('.node-group') === document.querySelector('.node-group:last-child')")
        page.evaluate("""(() => {
          const search = document.querySelector('#search');
          search.value = '';
          search.dispatchEvent(new Event('input'));
        })()""")
        assert page.evaluate(node_order) == list(reversed(dragged))
        assert (root / "chain-new.json").read_bytes() == before
        # Node order now lives in the workbench, shared across browsers.
        page.evaluate("""(async hosts => {
          const groups = orderedNodeVariants();
          const order = hosts.flatMap(key => groups.get(key).map(({node}) => node.id));
          const result = await request("node-display", {operation:"order", order, orderVersion:nodeDisplay.orderVersion});
          if (result.conflict) throw new Error("Unable to restore fixture order");
        })(""" + json.dumps(original) + ")")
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
        assert page.evaluate("""window.qaPolicyRepairs === 0 &&
            document.querySelector('#action-detail').innerText.includes('RemoteSigned') &&
            !document.querySelector('.policy-report details').open""")
        page.click("#action-cancel")
        assert page.evaluate("window.qaPolicyRepairs === 0")
        page.click('[data-tab="settings"]')
        assert page.evaluate("""document.querySelector('#policy-detail').textContent === t('policyHint') &&
            document.querySelector('#check-policy').textContent === t('terminalPolicyRepairAvailable')""")
        page.click("#check-policy")
        page.wait("document.querySelector('#action-dialog').open")
        page.click("#action-confirm")
        page.wait("window.qaPolicyRepairs === 1 && !document.querySelector('#action-dialog').open && !document.querySelector('#terminal-policy').classList.contains('policy-warning')")
        assert page.evaluate("document.querySelector('#terminal-policy').classList.contains('hidden')")
        page.click("#check-policy")
        page.wait("document.querySelector('#action-dialog').open")
        assert page.evaluate("""document.querySelector('#action-title').textContent === t('policyPassTitle') &&
            document.querySelector('#action-confirm').classList.contains('hidden') &&
            document.querySelector('#policy-status').dataset.state === 'ok'""")
        page.click(".policy-report summary")
        assert page.evaluate("document.querySelector('.policy-report dl').innerText.includes('RemoteSigned')")
        page.click("#action-cancel")
        page.click('[data-tab="nodes"]')
        print("PASS startup permission guidance, cancellation, confirmation and recheck")
        assert page.evaluate("document.querySelector('#minimize-terminals').classList.contains('hidden')")
        page.evaluate("terminalDesk.windowsChanged([{id:'live',file:'test',agent:'codex',title:'QA'}])")
        page.wait("document.querySelector('#minimize-terminals').offsetWidth>0")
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
        page.evaluate("terminalDesk.windowsChanged([])")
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
          !node.querySelector('.entry-files, [data-action=entry-agent]') &&
            node.querySelector('.entry-endpoints [data-action=edit-socks] .icon') &&
            node.querySelector('.entry-endpoints [data-action=edit-http] .icon') &&
            document.querySelectorAll('.node-table thead th').length === 3 &&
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
            const {id} = JSON.parse(options.body);
            const terminal = id === 'in-term-3-socks';
            const reply = terminal
              ? replies.shift() : {SOCKS: {ok: false, error: 'Legacy connection timed out'}};
            if (terminal && replies.length === 1) {
              return new Promise(resolve => { window.qaFinishTest = () => resolve(qaTestResponse(id, reply)); });
            }
            return qaTestResponse(id, reply);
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
            !!document.querySelector('.node-test .test-exit-flag[data-region=KR]')""")
        assert page.evaluate("""(() => {
          const flag = getComputedStyle(document.querySelector('.node-address-line .test-exit-flag'));
          return flag.width === '25px' && flag.height === '17.5px' && flag.backgroundPosition === '-425px -175px';
        })()""")
        assert page.evaluate("""fetch('/static/img/region-flags.png').then(response =>
            response.ok && response.headers.get('Content-Type') === 'image/png')""")
        assert not page.evaluate("document.querySelector('.node-test').textContent.includes('203.0.113.9')")
        print("PASS reload retains the latest test result for the entry")

        page.evaluate("""(async () => {
          const store = async (id, result) => acceptNodeDisplay((await (await qaTestResponse(id, result)).json()).display);
          await store('in-term-2-socks', {
            SOCKS: {ok: false, ip: '203.0.113.20', expected: '203.0.113.21'},
            HTTP: {ok: false, error: 'timeout'},
            locations: {'203.0.113.20': {location: 'Japan Tokyo'}}
          });
          await store('in-1', {SOCKS: {ok: false, ip: '203.0.113.30', expected: '203.0.113.31'},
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
              () => resolve(qaTestResponse(id, result))));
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
        exports = {p:p.read_bytes() for p in (root / 'startWtByProxyBat').glob('*.bat')}
        homes = []
        chosen_parent = root / "chosen-parent"
        chosen_parent.mkdir()
        page.evaluate("""(() => {
          const fetchOriginal = window.fetch.bind(window);
          window.qaOpenedFolders = [];

          window.fetch = (url, options) => {
            const payload = JSON.parse(options?.body || '{}');
            if (url === '/api/agent-environment' && payload.operation === 'pick-folder') {
              return Promise.resolve(new Response(JSON.stringify({path: window.qaPickPath || ''})));
            }
            if (url === '/api/open-folder' || (url === '/api/agent-environment' && payload.operation === 'open')) {
              window.qaOpenedFolders.push(payload.folder || payload.id);
              return Promise.resolve(new Response('{}'));
            }

            if (url === '/api/agent-script' && payload.operation === 'pick-app') {
              return Promise.resolve(new Response(JSON.stringify({path: window.qaPickedApps?.[payload.field] || ''})));
            }
            return fetchOriginal(url, options);
          };
        })()""")
        page.click('[data-tab="agentEnvironments"]')
        for agent in ("codex", "codex", "claude", "gemini"):
            page.click('#add')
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
            page.wait(f"!document.querySelector('#environment-dialog').open && state.agentEnvironments.some(item=>item.home==={json.dumps(selected_home)})")
            profile = Path(selected_home)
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
        assert exports == {p:p.read_bytes() for p in (root / 'startWtByProxyBat').glob('*.bat')}
        page.click('[data-tab="nodes"]')
        page.click('[data-action="edit-socks"]')
        assert page.evaluate("document.querySelector('#entry-form').elements.claudeHome === undefined")
        assert page.evaluate("document.querySelector('#entry-form').elements.nodeId.type === 'hidden'")
        assert page.evaluate("document.querySelector('#entry-target-address').textContent.includes(document.querySelector('.node-group').dataset.nodeHost)")
        page.click('[data-close="entry-dialog"]')
        print("PASS environment creation with chosen parent, no launcher exported")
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
            !!node.querySelector('.node-test.stale .test-exit-flag[data-region=KR]');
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
            return qaTestResponse(JSON.parse(options.body).id, {SOCKS: {ok: true, ip: '203.0.113.11'}});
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
        page.wait("document.querySelector('#action-dialog').open")
        page.click("#action-confirm")
        page.wait("!document.querySelector('#loading').open && !document.querySelector('#action-dialog').open")
        assert (root / "chain-new.json").read_bytes() == before
        print("PASS restore backup returns exact original configuration")
        assert exports == {p:p.read_bytes() for p in (root / 'startWtByProxyBat').glob('*.bat')}
        print("PASS restoring configuration leaves existing BAT files alone")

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
          return actions.length === 2 && new Set(actions.map(button => button.offsetTop)).size === 1;
        })()""")
        page.call("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844, "deviceScaleFactor": 1, "mobile": True})
        assert page.evaluate("""(() => {
          const actions = document.querySelector('.environment-actions');
          return actions.querySelectorAll('button').length === 2 && actions.scrollWidth <= actions.clientWidth;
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
        assert page.evaluate("""document.querySelectorAll('.environment-table th').length === 4 &&
            !document.querySelector('[data-action=env-generate], [data-action=env-scripts], #agent-scan, [data-script-app=editor]')""")
        page.click('[data-tab="settings"]')
        apps = root / "Custom Applications"
        apps.mkdir()
        terminal, editor = (apps / name for name in ("wt.exe", "example editor.exe"))
        for app in (terminal, editor):
            app.touch()
        defaults = page.evaluate("request('agent-script', {operation: 'apps'}).then(result => result.defaults)")
        assert Path(defaults["editor"]).is_absolute() and Path(defaults["editor"]).name.lower() == "notepad.exe"
        assert not defaults["terminal"] or Path(defaults["terminal"]).is_absolute() and Path(defaults["terminal"]).name.lower() == "wt.exe"
        for field, custom in (("terminal", terminal),):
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
        page.click('[data-script-app="terminal"]')
        page.wait("document.querySelector('#script-apps-dialog').open")
        page.click("#script-app-reset")
        assert page.evaluate("document.querySelector('#script-app-path').value") == defaults["terminal"]
        page.evaluate("document.querySelector('#script-apps-form').requestSubmit()")
        page.wait("!document.querySelector('#script-apps-dialog').open")
        print("PASS independent terminal settings, custom EXE and default restoration")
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
        assert not page.evaluate("!!document.querySelector('.environment-row [data-action=env-scripts]')")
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
        assert not page.evaluate("!!document.querySelector('.entry-files, .script-windows-popup')")
        page.call("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844, "deviceScaleFactor": 1, "mobile": True})
        page.wait("window.innerWidth === 390")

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
        page.click('[data-tab=settings]')
        assert page.evaluate("document.querySelector('#browser-toggle').textContent === t('browserEnable')")
        assert page.evaluate("!document.querySelector('.browser-tools input[type=checkbox]')")
        assert page.evaluate("""(() => {
          const toggle = document.querySelector('#browser-toggle');
          const log = document.querySelector('[data-browser-action=open-log]');
          return toggle.classList.contains("primary") && toggle.offsetHeight && log.offsetHeight;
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

        if page.evaluate("state.embeddedTerminals"):

            page.click('[data-tab="terminals"]')
            page.wait("!!window.Terminal && !!document.querySelector('.term-welcome [data-term=new]')")
            assert page.evaluate(r"""(() => {
              const encode = (key,opts={})=>consoleKey(new KeyboardEvent("keydown",{key,...opts}));
              const stream = key => [...consoleKey(new KeyboardEvent("keydown",{key,shiftKey:true}),true)
                .matchAll(/\x1b\[0;0;(\d+);1;0;1_/g)].map(m=>String.fromCharCode(Number(m[1]))).join("");
              const esc = "\x1b[27;1;27;1;0;1_\x1b[27;1;27;0;0;1_";
              return encode("Escape")+encode("Escape") === esc+esc &&
                stream("Tab")==="\x1b[Z" && stream("Enter")==="\x1b[200~\n\x1b[201~" &&
                encode("Enter",{shiftKey:true}).startsWith("\x1b[13;28;13;1;16;1_") &&
                encode("Enter",{ctrlKey:true}).startsWith("\x1b[13;28;10;1;8;1_") &&
                encode("ArrowRight",{altKey:true}).startsWith("\x1b[39;77;0;1;258;1_") &&
                encode("Tab",{shiftKey:true}).startsWith("\x1b[9;15;9;1;16;1_") &&
                encode("j",{ctrlKey:true}).startsWith("\x1b[74;36;10;1;8;1_") &&
                !encode("Escape",{isComposing:true}) && !encode("中") && !encode("c",{ctrlKey:true});
            })()""")
            result = page.evaluate(r"""(async () => {
              const host = document.createElement("div");
              document.body.appendChild(host);
              const term = new Terminal({cols:24, rows:9, scrollback:30, allowProposedApi:true});
              term.open(host);
              const output = text => new Promise(resolve=>term.write(text,resolve));
              const line = index => term.buffer.normal.getLine(index)?.translateToString(true);
              try {
                const reset = installConsoleHistory(term, true);
                const rule = "─".repeat(24);
                const frame = n => "\x1b[H" + Array.from({length:5},(_,i)=>"log-"+(i+n)+"\x1b[K").join("\r\n") +
                  "\r\n" + "中".repeat(12) + "x\r\n" + rule + "\r\n› \x1b[K\r\n" + rule + "\x1b[8;3H";
                await output(frame(0)+"1.PTY无法滚动");
                if (!line(7).startsWith("› 1.PTY") || line(6) !== rule || line(8) !== rule) return "prompt shifted";
                await output(frame(1)+frame(1)+frame(2));
                if (term.buffer.normal.baseY!==2 || line(0)!=="log-0" || line(1)!=="log-1") return "redraw";
                term.reset();
                reset();
                await output("first\r\nsecond\r\nthird\x1b[2S");
                if (term.buffer.normal.baseY!==2 || line(0)!=="first" || line(1)!=="second" || line(2)!=="third") return "scroll-up";
                await output("\x1b[2;7r\x1b[1S\x1b[r\x1b[?1049h\x1b[2S\x1b[?1049l");
                if (term.buffer.normal.baseY!==2) return "private region";
                return "ok";
              } finally { term.dispose(); host.remove(); }
            })()""")
            assert result == "ok", result
            print("PASS wide-character prompt alignment, scrollback on redraw and scroll regions")
            result = page.evaluate(r"""(async () => {
              const host = document.createElement("div");
              const term = new Terminal({cols:40,rows:10,scrollback:1000,allowProposedApi:true});
              const calls = [];
              const api = async op => {
                calls.push(op);
                if (op === "recent") return {cursor:10, before:1,
                  screen:Array.from({length:150},(_,i)=>"row "+(120+i)).join("\r\n")};
                if (op === "older") return {before:0,lines:120,cols:40,
                  text:Array.from({length:120},(_,i)=>"row "+i).join("\r\n")};
              };
              const history = pagedTerminalHistory({term,host,id:"test",replay:true},api,()=>true);
              try {
                await history.restore();
                const b = term.buffer.normal;
                const line = i => b.getLine(i).translateToString(true);
                if (calls.join()!=="recent" || line(0)!=="row 120") return "not lazy";
                term.scrollToLine(15);
                const top = line(b.viewportY);
                await Promise.all([history.older(),history.older()]);
                if (calls.join()!=="recent,older" || line(b.viewportY)!==top) return "viewport shifted";
                if (b.length!==270 || Array.from({length:270},(_,i)=>line(i)).some((s,i)=>s!=="row "+i)) return "gap";
                return "ok";
              } finally { history.reset(); term.dispose(); }
            })()""")
            assert result == "ok", result
            print("PASS lazy scrollback, request coalescing and stable viewport")
            result = page.evaluate(r"""(async () => {
              const term = new Terminal({cols:50,rows:10,allowProposedApi:true});
              const write = text => new Promise(resolve => term.write(text,resolve));
              const sent = [];
              let active = true;
              let missing = "";
              const nav = codexPromptNavigation(term,()=>active,data=>sent.push(data),{
                lookup:(anchor,valid)=>{ if (valid()) missing=anchor; },hide:()=>{}
              });
              const press = "\x1b[<0;8;1M", release = "\x1b[<0;8;1m";
              const sticky = "\x1b[H\x1b[2J\x1b[48;2;50;50;50m› 上一条消息\x1b[0m\r\n回复";
              const target = "\x1b[H\x1b[2J\x1b[48;2;50;50;50m    \r\n› 上一条消息\x1b[0m";
              try {
                await write("\x1b[?1049h\x1b[?1003;1006h");
                for (let i=0; i<16; i++) {
                  await write(sticky);
                  nav.input(press);
                  if (i%2) nav.input(release);
                  await write(target);
                  if (!(i%2)) nav.input(release);
                  await write(" ");
                }
                if (missing) return false;
                await write("\x1b[H\x1b[2J正文\r\n\r\n\r\n› 上一条消息");
                if (missing!=="上一条消息") return false;
                for (const cancel of ["a", "\x1b[<65;8;1M", "\x1b[<32;9;1M", "switch"]) {
                  await write(sticky);
                  nav.input(press);
                  if (cancel==="switch") active=false;
                  else nav.input(cancel);
                  nav.input(release);
                  await write(target);
                  active=true;
                }
                await write("\x1b[?1049l"+sticky);
                nav.input(press);
                nav.input(release);
                await write(target);
                return sent.length===16 && sent.every(s=>s==="\x1b[<64;8;1M".repeat(2));
              } finally { term.dispose(); }
            })()""")
            assert result
            print("PASS consecutive Codex sticky prompt clicks and cancellation")
            assert page.evaluate(r"""(async () => {
              const host = document.createElement("div"), target = document.createElement("div");
              host.append(target);
              const term = new Terminal();
              const output = text => new Promise(resolve=>term.write(text,resolve));
              const actions = [];
              let selected = true;
              installConsoleRightClick({term,host}, shift => {
                if (selected) actions.push(shift ? "single" : "copy");
                return selected;
              }, () => actions.push("paste"));
              target.addEventListener("mousedown", () => actions.push("vt"));
              function press(shiftKey=false) {
                const mouse = type => new MouseEvent(type,{bubbles:true,cancelable:true,button:2,shiftKey});
                target.dispatchEvent(mouse("mousedown"));
                target.dispatchEvent(mouse("contextmenu"));
              }
              try {
                press();
                selected = false;
                press();
                await output("\x1b[?1000h\x1b[?1006h");
                press();
                press(true);
                selected = true;
                press(true);
                host.className = "term-readback";
                target.className = "term-turns";
                press();
                selected = false;
                press();
                return actions.join() === "copy,paste,vt,paste,single,copy";
              } finally { term.dispose(); }
            })()""")
            page.click('[data-term="grid"]')
            page.wait("document.querySelectorAll('.term-empty').length === 4")
            page.click('.term-empty button')
            page.wait("document.querySelector('#term-picker').open && document.activeElement.matches('#term-direct :is(input,select)')")
            assert page.evaluate("""(() => {
              const form = document.querySelector('#term-direct');
              return form.querySelector('#term-node option[value]:not([value=""])') &&
                !!form.querySelector('#term-environment option .environment-logo') &&
                !document.querySelector('#term-legacy');
            })()""")
            for selector in ("#term-node","#term-environment"):
                page.open_select(selector)
                point = page.evaluate(f"""(() => {{
                  const r = document.querySelector('{selector}').getBoundingClientRect();
                  return {{x:r.left+r.width*.7, y:r.top-5}};
                }})()""")
                for event in ("mousePressed","mouseReleased"):
                    page.call("Input.dispatchMouseEvent",dict(type=event,button="left",clickCount=1,**point))
                page.wait(f"!document.querySelector('{selector}').matches(':open')")
            page.evaluate("document.querySelector('#term-new-alias').value='Alpha'")
            page.click('#term-new-avatar')
            page.click('#term-name [data-emoji-value="🚀"]')
            page.click('#term-name .primary')
            page.wait("document.querySelector('#term-new-symbol').textContent.includes('🚀')")
            page.click('#term-new-avatar')
            page.click('#term-name [data-emoji-value="🐛"]')
            page.click('[data-close="term-name"]')
            assert page.evaluate("document.querySelector('#term-new-symbol').textContent.includes('🚀')")

            assert page.evaluate("""(() => {
              const test = (ms, ip, location, ok=true) => ({at:Date.now(),result:{
                SOCKS:{ip,latencyMs:ms,ok}, HTTP:{ip:'192.0.2.9',ok:true,latencyMs:1},
                location:'Japan Tokyo  HTTP only', locations:{[ip]:{location}}
              }});
              const tests = [test(200,'192.0.2.1','Japan Tokyo  Slow'),
                test(22,'192.0.2.2','韩国 首尔  Fast ISP'),test(2,'192.0.2.3','Japan Tokyo  Failed',false)];
              const info = fastestSocks(tests);
              if (info.latency !== '22 ms' || info.region !== 'KR' || info.place !== '韩国 首尔' || info.city !== '首尔' ||
                  info.carrier !== 'Fast ISP' || info.stale) return false;
              tests[1].configRevision = 'obsolete';
              if (fastestSocks(tests).latency !== '200 ms') return false;
              if (fastestSocks([test(0,'192.0.2.2','')]).place) return false;
                return !!document.querySelector('#term-environment option .environment-logo') &&
                    !!document.querySelector('#term-node option :is(.test-exit-flag,.unknown-region)');
            })()""")
            page.click('[data-close="term-picker"]')
            assert page.evaluate("""(() => {
                const entry = state.entries.find(e=>e.launchKey);
                const env = state.agentEnvironments.find(e=>e.agent==='codex');
                const file = `startWtByProxyBat/desk-${entry.launchKey}-${env.id}`;
              const original = scriptWindows.rows();
              const list = document.querySelector('#term-list'), running = document.querySelector('#term-running');
              const search = document.querySelector('#term-filter');
              const closed = document.querySelector('#term-closed');
              try {
                const items = [
                  {id:'live', file, agent:'codex', emoji:'🚀', workState:'working', cwd:'C:/example', title:'Test <b>title</b>'},
                  {id:'saved', file, agent:'codex', closed:true, canEditArguments:true,
                   iconImage:btoa('x'.repeat(6400))},
                  {id:'plain', file, agent:'codex', unreadReply:true}
                ];
                terminalDesk.windowsChanged(items);
                if (!running.checked || !closed.checked || document.querySelector("#term-all-envs") || !list.querySelector('[data-id=saved]') ||
                    list.querySelectorAll('.term-record').length !== 3 ||
                    list.querySelector('[aria-expanded=false]') || !list.querySelector('.term-signal[data-state=working] .term-avatar') ||
                    !list.querySelector('.term-signal[data-state=done]') || list.querySelector('.script-window-work,.term-status')) return false;
                const unread = list.querySelector('[data-record=plain] .term-unread');
                if (list.querySelectorAll('.term-unread').length !== 1 || !unread || unread.offsetWidth < 10 ||
                    !unread.parentElement.getAttribute('aria-label').includes(t('taskbarUnread'))) return false;
                items[2].unreadReply = false;
                terminalDesk.windowsChanged(items);
                if (list.querySelector('.term-unread')) return false;
                items[2].workState = 'done';
                terminalDesk.windowsChanged(items);
                if (!list.querySelector('[data-record=plain] .term-unread')) return false;
                closed.click();
                if (list.querySelector('[data-id=saved]')) return false;
                const menu = document.querySelector('#sidebar-toggle');
                const width = document.querySelector('.sidebar').offsetWidth;
                menu.click();
                const compact = document.querySelector('.sidebar').offsetWidth < width;
                menu.click();
                if (!compact) return false;
                if (list.querySelector('.term-node, .term-env, [data-term=group]') ||
                    !list.querySelector('.term-record .term-address') || !list.querySelector('.term-record .term-path')) return false;
                const first = list.querySelector('.term-record > button');
                first.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowDown',altKey:true,bubbles:true}));
                if (list.querySelector('.term-record').dataset.record !== 'plain') return false;
                search.value = 'test title';
                search.dispatchEvent(new Event('input'));
                const target = list.querySelector('[data-id=live]');
                if (!target || list.querySelectorAll('.term-record').length !== 1) return false;
                target.dispatchEvent(new PointerEvent('pointerover',{bubbles:true}));
                const tooltip = document.querySelector('#tooltip');
                if (!tooltip.hidden || target.hasAttribute('data-tooltip')) return false;
                list.querySelector('[data-term=details][data-id=live]').click();
                const detail = document.querySelector('#term-details');
                if (!detail.open || !detail.textContent.includes('<b>title</b>') || detail.querySelector('b') ||
                    !detail.querySelector('.tooltip-folder') || !detail.querySelector('.term-detail-node textarea') ||
                    !detail.querySelector('.term-detail-env textarea') || !detail.querySelector('[type=submit]').disabled)
                  return false;
                const note = detail.querySelector('[name=envNote]');
                note.value = 'Discarded PTY note';
                note.dispatchEvent(new Event('input',{bubbles:true}));
                if (detail.querySelector('[type=submit]').disabled) return false;
                detail.querySelector('[data-close]').click();
                list.querySelector('[data-term=details][data-id=live]').click();
                if (note.value === 'Discarded PTY note') return false;
                detail.close();
                search.value = '';
                search.dispatchEvent(new Event('input'));
                if (list.querySelectorAll('.term-record').length !== 2) return false;
                running.click();
                closed.click();
                if (list.querySelectorAll('.term-record').length !== 1 || !list.querySelector('[data-id=saved]')) return false;
                running.click();
                const live = list.querySelector('[data-id=live]');
                const saved = list.querySelector('[data-id=saved]');
                const plain = list.querySelector('[data-id=plain]');
                if (list.querySelector('.term-shortcuts [data-term=restore], .term-line .term-profile, .term-meta .node-metrics') ||
                    [...list.querySelectorAll('.term-record')].some(card => {
                      const metrics = card.querySelector('.node-metrics');
                      if (!metrics) return false;
                      const info = metrics.getBoundingClientRect();
                      const ip = card.querySelector('.term-address').getBoundingClientRect();
                      return info.bottom > ip.top || Math.abs(info.right - ip.right) > 1;
                    }) ||
                    !list.querySelector('.term-shortcuts [data-term=restore-wt]') ||
                    saved.querySelector('.term-profile-dir') || !saved.querySelector('.term-meta .term-profile') ||
                    !saved.querySelector('.term-meta .term-address')) return false;
                saved.click();
                const preview = document.querySelector('#action-dialog');
                if (!preview.open || preview.querySelector('#action-title').textContent !== t('termResume') ||
                    !preview.querySelector('.term-preview-target .environment-logo') ||
                    !preview.querySelector('.term-preview-target .tooltip-folder') ||
                    !preview.querySelector('.term-preview-target :is(.test-exit-flag,.unknown-region)') ||
                    !preview.querySelector('.term-preview-command').textContent.includes(t('termNoArgs'))) return false;
                preview.querySelector('#action-cancel').click();
                if (preview.open) return false;
                saved.dispatchEvent(new MouseEvent('contextmenu', {bubbles:true, cancelable:true}));
                document.querySelector('#term-menu [data-term=forget]').click();
                if (!preview.open || preview.querySelector('#action-title').textContent !== t('forgetAgentWindow') ||
                    !preview.querySelector('.term-preview-title .term-avatar img') ||
                    !preview.querySelector('.term-preview-target .environment-logo') ||
                    !preview.querySelector('.term-preview-target .tooltip-folder') ||
                    !preview.querySelector('.term-preview-target :is(.test-exit-flag,.unknown-region)')) return false;
                preview.querySelector('#action-cancel').click();
                if (preview.open || !list.querySelector('[data-id=saved]')) return false;
                const pulse = live.querySelector('.term-avatar');
                const motion = pulse.getAnimations().find(a=>a.animationName === 'term-breathe');
                if (motion) {
                  motion.pause();
                  motion.currentTime = 0;
                  const base = pulse.getBoundingClientRect().width;
                  motion.currentTime = 900;
                  if (Math.abs(base - pulse.offsetWidth) > .05 ||
                      Math.abs(pulse.getBoundingClientRect().width - base - 10) > .05) return false;
                }
                const flat = live.querySelector('.term-avatar').textContent === '🚀' &&
                  live.querySelector('.term-wt') && !live.querySelector('.term-kind') &&
                  live.querySelector('.term-profile .environment-logo') && saved.querySelector('.term-avatar img') &&
                  plain.querySelector('.term-avatar .environment-logo');
                terminalDesk.windowsChanged([]);
                const picker = document.querySelector('#term-picker');
                document.querySelector('.term-toolbar [data-term=new]').click();
                if (picker.querySelector('#term-new-alias').value ||
                    picker.querySelector('#term-new-symbol').textContent.includes('🚀')) return false;
                if (!picker.querySelector('#term-embedded') || !picker.querySelector('#term-external') ||
                    picker.querySelector('[data-launch]')) return false;
                picker.close();
                return !!flat && !list.querySelector('.term-unused');
              } finally {
                search.value = '';
                running.checked = closed.checked = true;
                running.dispatchEvent(new Event('change'));
                terminalDesk.windowsChanged(original);
              }
            })()""")
            page.click('[data-tab="nodes"]')
            page.wait("document.querySelector('#terminal-workspace').classList.contains('hidden')")
            assert not list(root.glob(".proxy-manager-terminal-host*.json"))

            print("PASS embedded terminal chooser, filtering, four panes, cancellation and lazy startup")
            verify_terminal_identity_and_links(page)
        assert exports == {p:p.read_bytes() for p in (root / 'startWtByProxyBat').glob('*.bat')}
        page.evaluate("sessionStorage.setItem('proxy-manager-window-panels:'+state.configPath, '[{}]')")
        page.call("Page.reload", {"ignoreCache": True})
        page.wait("!!document.querySelector('.node-table')")
        assert not page.evaluate("!!document.querySelector('.script-windows-popup, .entry-files')")
        print("PASS reload ignores obsolete BAT panels")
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
