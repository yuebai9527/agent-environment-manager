"use strict";

// ConPTY can send a scroll-up instruction instead of line feeds. xterm.js 6
// removes those rows. Preserve them in the normal buffer, including colors.
function installConsoleHistory(term, legacy) {
  function reset() {
    snapshot = undefined;
    // The old host already wraps its screen into individual physical rows.
    if (legacy) term.write("\x1b[?7l");
  }
  let snapshot;
  reset();
  // xterm.js 6 has no public API to prepend styled rows to scrollback. Keep
  // the adapter bounded to this version and leave VT rendering alone if absent.
  const service = term._core?._bufferService;
  if (!service?._onScroll?.fire || !service.buffer?.lines?.get(0)?.clone) return reset;
  function prepend(lines) {
    const b = service.buffer;
    const trim = Math.max(0, b.lines.length + lines.length - b.lines.maxLength);
    b.lines.splice(b.ybase, 0, ...lines);
    b.ybase += lines.length - trim;
    b.ydisp = service.isUserScrolling ? Math.max(0, b.ydisp - trim) : b.ybase;
    service._onScroll.fire(b.ydisp);
  }
  term.parser.registerCsiHandler({final:"S"}, params => {
    const b = service.buffer;
    if (term.buffer.active.type !== "normal" || b.scrollTop !== 0 || params.length > 1) return false;
    const count = Math.min(params[0] || 1, b.scrollBottom + 1);
    prepend(Array.from({length:count}, (_, i) => b.lines.get(b.ybase + i).clone()));
    return false; // xterm still performs the requested scroll within its margins.
  });
  if (!legacy) return reset;
  // Windows 10's inbox host can repaint the entire viewport instead of
  // reporting a scroll. Recover only lines observed in the previous frame.
  const lineText = line => line.translateToString(true).trim();
  function capture() {
    const b = service.buffer;
    if (term.buffer.active.type !== "normal" || b.scrollTop !== 0 || b.scrollBottom !== term.rows - 1) return;
    const rows = Array.from({length:term.rows}, (_, i) => b.lines.get(b.ybase + i).clone());
    snapshot = {base:b.ybase, rows, text:rows.map(lineText)};
  }
  function finish() {
    const before = snapshot;
    snapshot = undefined;
    const b = service.buffer;
    if (!before || b.ybase !== before.base || term.buffer.active.type !== "normal") return;
    const head = Array.from({length:Math.min(16,term.rows)}, (_, i) => lineText(b.lines.get(b.ybase + i)));
    let shift = 0, best = 0;
    // Require an overlapping run of distinct lines. An edited prompt, a
    // spinner or an in-place refresh must never add scrollback.
    for (let n = 0; n < term.rows - 1; n++) {
      const limit = Math.min(head.length, term.rows - n);
      let matches = 0, differences = 0, first = "", distinct = false;
      for (let i = 0; i < limit; i++) {
        const line = head[i];
        if (line !== before.text[n + i]) {
          if (++differences > 2) break;
        } else if (line) {
          if (!first) first = line;
          else if (line !== first) distinct = true;
          matches++;
        }
      }
      if (distinct && matches > best) { best = matches; shift = n; }
    }
    if (!shift || best < 2) return;
    prepend(before.rows.slice(0, shift));
  }
  term.parser.registerCsiHandler({final:"H"}, params => {
    finish();
    if ((params[0] || 1) <= 3 && (params[1] || 1) === 1) capture();
    return false;
  });
  term.parser.registerCsiHandler({prefix:"?", final:"h"}, params => {
    if (params.includes(25)) finish();
    return false;
  });
  term.onResize(() => { snapshot = undefined; });
  return reset;
}

// SerializeAddon preserves the mouse protocol but omits the encoding. With
// the default binary encoding the PTY never receives xterm's SGR wheel data.
function terminalMouseEncoding(term) {
  const encoding = term._core?.coreMouseService?.activeEncoding;
  return encoding === "SGR" ? "\x1b[?1006h" : encoding === "SGR_PIXELS" ? "\x1b[?1016h" : "";
}

function replayInputModes(term) {
  const {modes} = term;
  const mouse = {x10:9, vt200:1000, drag:1002, any:1003}[modes.mouseTrackingMode];
  return (term.buffer.active.type === "alternate" ? "\x1b[?1049h" : "") +
    (modes.bracketedPasteMode ? "\x1b[?2004h" : "") +
    (modes.sendFocusMode ? "\x1b[?1004h" : "") +
    (modes.applicationCursorKeysMode ? "\x1b[?1h" : "") +
    terminalMouseEncoding(term) + (mouse ? "\x1b[?" + mouse + "h" : "");
}

// A clipped checkpoint made by an older client can contain only the changing
// cells of the Codex footer. Missing scrollback alone doesn't mean a bad frame.
function incompleteCodexPrompt(term) {
  const b = term.buffer.active;
  if (b.type !== "alternate" || !term.modes.bracketedPasteMode || b.cursorX < 2 ||
      b.cursorY < Math.floor(term.rows / 2) || term._core?.coreService?.isCursorHidden) return false;
  const line = b.getLine(b.cursorY);
  if (!line?.getCell(0)?.isBgDefault() || line.translateToString(true).trimStart().startsWith("›")) return false;
  for (let y = b.cursorY + 1; y < term.rows; y++) {
    if (/\? for shortcuts|\bRL:|\[CTX\]|cache-[wr]\b/.test(b.getLine(y)?.translateToString(true))) return true;
  }
  return false;
}

// Codex's pinned question leads to a padded message block. Its previous
// question becomes clickable only after moving two more rows upward.
function codexPromptNavigation(term, isLive, sendWheel, fallback) {
  let jump, watch;
  const clear = () => {
    jump = watch = undefined;
    fallback?.hide();
  };
  const enabled = () => term.buffer.active.type === "alternate" && term.modes.mouseTrackingMode === "any" &&
    term._core?.coreMouseService?.activeEncoding === "SGR" && isLive();
  const text = line => line?.translateToString(true).trim() || "";
  const background = line => line?.getCell(0)?.getBgColor() ?? -1;
  function check() {
    if (fallback?.reading) return;
    if (watch && !term.modes.synchronizedOutputMode) {
      const b = term.buffer.active;
      if (!enabled() || text(b.getLine(0)).startsWith("›")) return clear();
      // Confirm the clicked message moved down as requested. Very long
      // turns can lack a native header even after scrolling past the padding.
      if (!watch.requested && [2,3,4].some(i => text(b.getLine(i)) === watch.anchor)) {
        const pending = watch;
        pending.requested = true;
        fallback.lookup(pending.anchor.slice(1).trim(), () => pending === watch && enabled());
      }
    }
    if (!jump) return;
    if (performance.now() > jump.until || !enabled() || term.hasSelection()) return clear();
    if (!jump.released || term.modes.synchronizedOutputMode) return;
    const b = term.buffer.active, pad = b.getLine(0), question = b.getLine(1);
    if (text(pad) || background(pad) !== jump.bg || background(question) !== jump.bg ||
        !text(question).startsWith("›")) return;
    const wheel = "\x1b[<64;" + jump.column + ";1M";
    clear();
    if (fallback) watch = {anchor:text(question)};
    sendWheel(wheel.repeat(2));
  }
  function input(data) {
    if (fallback?.reading) return;
    // Only unmodified left clicks on the sticky row. A drag, wheel,
    // keyboard input, focus loss or another pane cancels the pending jump.
    const event = /^\x1b\[<0;(\d+);1([Mm])$/.exec(data);
    if (!event) {
      if ((jump || watch) && !/^\x1b\[<35;/.test(data) && data !== "\x1b[O" && data !== "\x1b[I") clear();
      return;
    }
    if (event[2] === "m") {
      if (!jump || jump.column !== event[1]) return clear();
      jump.released = true;
      check();
      return;
    }
    clear();
    if (!enabled()) return;
    const b = term.buffer.active, first = b.getLine(0), bg = background(first);
    if (bg < 0 || !text(first).startsWith("›") || background(b.getLine(1)) === bg) return;
    jump = {column:event[1], bg, until:performance.now()+1200, released:false};
  }
  term.onResize(clear);
  term.buffer.onBufferChange(clear);
  term.onWriteParsed(check);
  return {input,clear};
}

// OSC 8 carries a target separately from its visible label. Plain output and
// transcript text use the same target validation, never an arbitrary URI scheme.
function terminalLinkTarget(value) {
  if (!value || /[\x00-\x1f]/.test(value)) return null;
  try {
    if (/^https?:\/\//i.test(value)) return {url:new URL(value).href};
    if (/^file:/i.test(value)) {
      const file = new URL(value);
      if (file.host) return null;
      value = decodeURIComponent(file.pathname);
    }
  } catch { return null; }
  if (!/^\/?[A-Za-z]:[\\/]/.test(value)) return null;
  const path = value.replace(/^\//, "").replace(/(?::\d+(?::\d+)?|#L\d+(?:C\d+)?(?:-L?\d+)?)$/i, "");
  return {path};
}

function terminalTextLinks(text) {
  const pattern = /!?\[[^\]\r\n]{1,240}\]\(<?((?:https?:\/\/|file:\/|\/?[a-z]:[\\/])(?:[^()\r\n]|\([^()\r\n]*\))+?)>?\)|["'`]((?:file:\/|\/?[a-z]:[\\/])[^"'`\r\n]+)["'`]|(?:https?:\/\/|file:\/|\/?[a-z]:[\\/])[^\s<>"'`，。；！？、【】「」“”]+/gi;
  const links = [];
  for (const match of text.matchAll(pattern)) {
    let raw = match[1] || match[2] || match[0];
    if (!match[1] && !match[2]) {
      raw = raw.replace(/[.,:;!?）\]}]+$/g, "");
      if (raw.endsWith(")") && !raw.includes("(")) raw = raw.replace(/\)+$/, "");
    }
    if (terminalLinkTarget(raw)) links.push({start:match.index, length:match[1] || match[2] ? match[0].length : raw.length, raw});
  }
  return links;
}

function openTerminalLink(id, value) {
  const target = terminalLinkTarget(value);
  if (!target) return toast(t("error.terminal_link_invalid"), true);
  if (target.url) return window.open(target.url, "_blank", "noopener,noreferrer");
  if (!state.terminalLinks) return toast(t("error.upgradeRequired"), true);
  request("terminal", {operation:"open-link", id, path:target.path}).then(result => {
    if (result.opened === "reveal") toast(t("termLinkRevealed"));
  }).catch(error => toast(errorText(error),true));
}

// Match only the hovered logical line. Map UTF-16 offsets back to actual terminal
// cells so Chinese text, emoji and links spanning wrapped rows remain clickable.
function terminalLineLinks(term, line, handler) {
  const buffer = term.buffer.active;
  const limit = Math.ceil(4096 / term.cols);
  let first = line - 1, last = first;
  while (first > 0 && line - 1 - first < limit && buffer.getLine(first)?.isWrapped) first--;
  while (last - first < limit && buffer.getLine(last + 1)?.isWrapped) last++;
  const cells = [];
  let text = "";
  for (let y = first; y <= last; y++) {
    const row = buffer.getLine(y);
    if (!row) break;
    // Windows may pad an earlier wrapped row with empty cells on resize.
    // Only drop the unprinted cells, never spaces that belong to a filename.
    let end = row.length;
    while (end && !row.getCell(end-1).getChars() && row.getCell(end-1).getWidth()) end--;
    for (let x = 0; x < end; x++) {
      const cell = row.getCell(x);
      const width = cell.getWidth();
      if (!width) continue;
      const chars = cell.getChars() || " ";
      const point = {x:x+1,y:y+1,width};
      for (let i=0; i<chars.length; i++) cells.push(point);
      text += chars;
    }
  }
  return terminalTextLinks(text).map(({start,length,raw}) => {
    const a = cells[start], b = cells[start+length-1];
    return {...handler, text:raw, range:{start:{x:a.x,y:a.y},end:{x:b.x+b.width-1,y:b.y}}};
  });
}

function terminalLinkHandler(host, id) {
  let start;
  const hint = document.createElement("div");
  hint.className = "term-link-hint";
  hint.hidden = true;
  host.append(hint);
  host.addEventListener("mousedown", event => {
    start = event.button === 0 && !event.shiftKey ? {x:event.clientX,y:event.clientY} : null;
  },true);
  host.addEventListener("mousemove", event => {
    if (start && Math.hypot(event.clientX-start.x,event.clientY-start.y) > 4) start = null;
  },true);
  return {
    allowNonHttpProtocols:true,
    hover(event, raw) {
      const target = terminalLinkTarget(raw);
      hint.textContent = target ? target.path || target.url : t("error.terminal_link_invalid");
      hint.classList.toggle("at-top", event.clientY > host.getBoundingClientRect().bottom - 55);
      hint.hidden = false;
    },
    leave() { hint.hidden = true; },
    activate(event, raw) {
      if (!start || event.button !== 0 || event.shiftKey || event.altKey ||
          Math.hypot(event.clientX-start.x,event.clientY-start.y) > 4) return;
      start = null;
      hint.hidden = true;
      openTerminalLink(id,raw);
    }
  };
}

function terminalReadbackText(element, text, id) {
  let from = 0;
  for (const {start, length, raw} of terminalTextLinks(text)) {
    const link = document.createElement("a");
    link.textContent = text.slice(start,start+length);
    link.href = terminalLinkTarget(raw).url || "#";
    link.dataset.tooltip = raw;
    link.onclick = event => {
      event.preventDefault();
      if (!event.shiftKey && !window.getSelection()?.toString()) openTerminalLink(id, raw);
    };
    element.append(text.slice(from,start), link);
    from = start + length;
  }
  element.append(text.slice(from));
}

// Keep the live screen intact behind a read-only view. Never paste transcript data.
const supportsReadback = row => ["codex","claude","gemini","antigravity"].includes(row.agent);
function agentReadback(engine, call) {
  const {host, term, id} = engine;
  const root = document.createElement("section");
  root.className = "term-readback";
  root.hidden = true;
  root.innerHTML = '<button type="button" class="term-previous"></button><div class="term-turns" tabindex="0"></div>' +
    '<button type="button" class="term-return"></button>';
  const [previous, turns, back] = root.children;
  host.append(root);
  let generation = 0, target;
  const hide = () => {
    generation++;
    target = null;
    root.hidden = true;
    root.classList.remove("reading");
    turns.replaceChildren();
  };
  function header(entry) {
    target = entry;
    previous.hidden = !entry;
    previous.textContent = entry ? "› " + entry.prompt.replace(/\s+/g," ") : "";
    previous.dataset.tooltip = t("termPreviousPrompt");
  }
  async function lookup(anchor, valid) {
    const ticket = ++generation;
    try {
      const data = await call("previous-prompt",{id,anchor});
      if (ticket !== generation || !valid() || !data.previous) return;
      header(data.previous);
      root.hidden = false;
    } catch { /* Optional lookup must not disrupt native scrolling. */ }
  }
  async function read(latest = false) {
    if (previous.disabled || (!latest && !target)) return;
    if (latest && root.classList.contains("reading")) return back.click();
    hideTooltip();
    const ticket = generation;
    previous.disabled = true;
    try {
      const entry = await call("previous-prompt",latest ? {id,latest:true} : {id,key:target.key});
      if (ticket !== generation || !host.isConnected) return;
      if (!entry.key || (!latest && entry.key !== target.key)) {
        hide();
        toast(t("termNoTranscript"));
        return;
      }
      root.hidden = false;
      const question = document.createElement("strong"), answer = document.createElement("div");
      terminalReadbackText(question, "› " + entry.prompt, id);
      terminalReadbackText(answer, entry.answer || t("termNoFinalAnswer"), id);
      turns.prepend(question,answer);
      header(entry.previous);
      back.textContent = t("termBackLive");
      root.classList.add("reading");
      turns.scrollTop = 0;
      turns.focus({preventScroll:true});
    } catch (error) { toast(errorText(error),true); }
    finally { previous.disabled = false; }
  }
  previous.onclick = () => read();
  back.onclick = () => { hide(); term.focus(); };
  root.onkeydown = event => {
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      back.click();
    }
  };
  root.onpointerdown = event => event.stopPropagation();
  root.onwheel = event => {
    if (root.classList.contains("reading")) {
      if (event.target === previous || event.target === back) turns.scrollTop += event.deltaY;
      event.stopPropagation();
    } else {
      event.preventDefault();
      event.stopPropagation();
      host.querySelector(".xterm-screen")?.dispatchEvent(new WheelEvent("wheel", {
        bubbles:true, cancelable:true, clientX:event.clientX, clientY:event.clientY,
        deltaMode:event.deltaMode, deltaY:event.deltaY, deltaX:event.deltaX,
        shiftKey:event.shiftKey, altKey:event.altKey, ctrlKey:event.ctrlKey, metaKey:event.metaKey,
      }));
    }
  };
  return {lookup,hide,latest:() => read(true),get reading() { return root.classList.contains("reading"); }};
}

// A ConPTY byte stream is a series of screen edits, not a list of messages.
// Resume from a complete screen. Older pages contain only rendered rows and
// are decoded in a separate terminal that has no connection to the PTY.
function pagedTerminalHistory(engine, call, alive) {
  const {term,host,id} = engine;
  const page = 120, service = term._core?._bufferService;
  const serializer = new SerializeAddon.SerializeAddon();
  term.loadAddon(serializer);
  const notice = document.createElement("span");
  notice.className = "term-history-note";
  notice.hidden = true;
  host.append(notice);
  const write = (target,text) => new Promise(resolve => target.write(text, resolve));
  let before = 0, head = 0, marker, clipped = false, loading, saving, timer, epoch = 0;
  let dirty = false, savedAt = -Infinity;
  const size = () => ({cols:term.cols,rows:term.rows});
  const pin = line => term.buffer.active.type === "normal"
    ? term.registerMarker(line - term.buffer.normal.baseY - term.buffer.normal.cursorY)
    : service.buffers.normal.addMarker(line);
  let noticeTimer;
  function note(overscroll = false) {
    const b = term.buffer.active;
    clearTimeout(noticeTimer);
    notice.hidden = b.type !== "normal" || b.viewportY > 0 || !b.baseY ||
      (!loading && (overscroll !== true || !clipped || before || b.baseY < term.rows));
    notice.textContent = t(loading ? "termHistoryLoading" : "termHistoryStart");
    if (!notice.hidden && !loading) noticeTimer = setTimeout(() => { notice.hidden = true; }, 1400);
  }
  function reset(truncated = false) {
    epoch++;
    clearTimeout(timer);
    clearTimeout(noticeTimer);
    timer = null;
    marker?.dispose();
    marker = undefined;
    head = before = 0;
    clipped = truncated;
    dirty = false;
    notice.hidden = true;
  }
  async function restore() {
    if (!engine.replay || !service) return;
    let entry;
    try { entry = await call("recent",{id,...size()}); } catch { return; }
    if (!entry?.cursor || !alive()) return;
    await write(term,"\x1b[?7h" + entry.screen);
    if (!alive()) return;
    engine.cursor = entry.cursor;
    head = before = entry.before;
    clipped = !!entry.clipped;
    engine.checkClippedFrame = clipped;
    marker = pin(0);
    savedAt = performance.now();
    note();
  }
  function schedule() {
    dirty = true;
    if (saving || timer || !service) return;
    timer = setTimeout(save, Math.max(140, savedAt + 1800 - performance.now()));
  }
  async function save() {
    timer = null;
    // Never checkpoint in the middle of an escape, a resize or a synchronized frame.
    if (!alive() || engine.replay || engine.redrawing || engine.receiving || !engine.cursor || term.modes.synchronizedOutputMode ||
        term._core._inputHandler?._parser?.currentState !== 0) return;
    const b = term.buffer.normal, store = service.buffer;
    if (marker && (marker.isDisposed || marker.line > b.baseY)) reset(true);
    const stamp = epoch;
    let next;
    dirty = false;
    saving = true;
    savedAt = performance.now();
    try {
      const start = marker?.line || 0;
      const boundary = start + Math.max(0,Math.floor((b.baseY-start)/page)-1)*page;
      // Always retain one complete page plus the partial page beside the screen.
      let screen = serializer.serialize({scrollback:b.baseY-boundary}) + terminalMouseEncoding(term);
      if (store.scrollTop || store.scrollBottom !== term.rows-1) {
        screen += '\x1b[' + (store.scrollTop+1) + ';' + (store.scrollBottom+1) + 'r';
      }
      // Relative cursor reconstruction can be off by one after wide glyphs
      // on the alternate screen. Preserve a pending wrap at the right edge.
      const active = term.buffer.active;
      if (active.cursorX < term.cols) {
        const y = active.cursorY - (term.modes.originMode ? store.scrollTop : 0);
        screen += '\x1b[' + (y+1) + ';' + (active.cursorX+1) + 'H';
      }
      if (term._core.coreService?.isCursorHidden) screen += "\x1b[?25l";
      const pages = [];
      const bytes = value => new Blob([JSON.stringify(value)]).size;
      let length = bytes(screen), previous = head;
      if (length > 940000) return;
      for (let end=boundary; end>start; end-=page) {
        const part = serializer.serialize({range:{start:end-page,end:end-1},excludeAltBuffer:true,excludeModes:true});
        length += bytes(part);
        if (length > 940000) { clipped = true; previous = 0; break; }
        pages.unshift(part);
      }
      next = pin(boundary);
      const result = await call("checkpoint",{id,...size(),screenFormat:2,cursor:engine.cursor,screen,pages,before:previous,clipped});
      if (!alive() || stamp !== epoch) return;
      if (result.saved) {
        marker?.dispose();
        marker = next;
        next = null;
        head = result.before;
        clipped ||= result.clipped;
      } else if (result.resync) {
        marker?.dispose();
        marker = undefined;
        clipped ||= !!before;
        before = head = 0;
        dirty = true;
      }
    } catch { /* Cache failure must not interrupt terminal input. */ }
    finally {
      next?.dispose();
      saving = false;
      if (dirty && alive()) schedule();
    }
  }
  async function fetchPage() {
    const key = before, stamp = epoch;
    const part = await call("older",{id,before:key});
    if (!alive() || stamp !== epoch || key !== before) return false;
    if (!part.lines) { before = 0; clipped = true; return false; }
    const temp = new Terminal({cols:part.cols,rows:part.lines+1,scrollback:10000,allowProposedApi:true});
    try {
      temp.loadAddon(new Unicode11Addon.Unicode11Addon());
      temp.unicode.activeVersion = "11";
      await write(temp,part.text);
      if (!alive() || stamp !== epoch || term.buffer.active.type !== "normal") return false;
      const src = temp._core._bufferService.buffer;
      const last = temp.registerMarker(part.lines-src.ybase-src.y);
      if (temp.cols !== term.cols) temp.resize(term.cols,temp.rows);
      const b = service.buffer;
      const count = Math.min(last.line,b.lines.maxLength-b.lines.length);
      if (count <= 0) { clipped = true; before = 0; return false; }
      const lines = Array.from({length:count},(_,i) => src.lines.get(last.line-count+i).clone());
      // Shift the viewport by the same amount as the buffer. No movement of
      // the live cursor or of the line being read while new output arrives.
      b.lines.splice(0,0,...lines);
      b.ybase += count;
      b.ydisp += count;
      before = count < last.line ? 0 : part.before;
      clipped ||= part.clipped || count < last.line;
      service._onScroll.fire(b.ydisp);
      term.refresh(0,term.rows-1);
      return true;
    } finally { temp.dispose(); }
  }
  function older() {
    if (loading) return loading;
    if (!before || !alive() || term.buffer.active.type !== "normal") return Promise.resolve(false);
    loading = fetchPage().catch(() => false).finally(() => { loading = null; if (alive()) note(); });
    note();
    return loading;
  }
  term.onScroll(() => {
    if (!alive() || engine.replay) return;
    const b = term.buffer.active;
    if (b.viewportY < b.baseY && b.viewportY <= Math.min(45,term.rows)) older();
    note();
  });
  term.onResize(() => { if (!engine.replay && engine.cursor) schedule(); });
  term.buffer.onBufferChange(note);
  return {restore, reset, schedule, older, overscroll:() => before ? older() : note(true), async top() {
    term.scrollToTop();
    while (alive() && term.buffer.active.viewportY === 0 && await older()) {
      term.scrollToTop();
    }
  }};
}

// ConPTY treats a bare ESC as the prefix of the next VT sequence. Deliver
// discrete Windows key events for control/navigation keys on every Agent.
// Printable text, IME composition, paste and mouse reports stay with xterm.
const consoleKeys = {
  Escape:[27,1,27], Tab:[9,15,9], Enter:[13,28,13], Backspace:[8,14,8],
  Home:[36,71,0,true], End:[35,79,0,true], PageUp:[33,73,0,true], PageDown:[34,81,0,true],
  Insert:[45,82,0,true], Delete:[46,83,0,true], ArrowLeft:[37,75,0,true],
  ArrowUp:[38,72,0,true], ArrowRight:[39,77,0,true], ArrowDown:[40,80,0,true],
};
function consoleKey(event, streamMode = false) {
  if (event.isComposing || event.keyCode === 229 || event.metaKey || event.getModifierState?.("AltGraph")) return "";
  const {key,ctrlKey,altKey,shiftKey} = event;
  // Windows Node TTYs discard Shift on CR and Tab. Only use stream
  // sequences inside a CLI that has explicitly enabled bracketed paste.
  if (streamMode && shiftKey && !ctrlKey && !altKey && (key === "Enter" || key === "Tab")) {
    const sequence = key === "Tab" ? "\x1b[Z" : "\x1b[200~\n\x1b[201~";
    return Array.from(sequence,c => {
      const prefix = "\x1b[0;0;" + c.charCodeAt(0);
      return prefix + ";1;0;1_" + prefix + ";0;0;1_";
    }).join("");
  }
  let spec = Object.hasOwn(consoleKeys,key) && consoleKeys[key];
  if (/^F(?:[1-9]|1[0-2])$/.test(key)) {
    const n = Number(key.slice(1));
    spec = [111+n, n <= 10 ? 58+n : 76+n, 0];
  }
  if (ctrlKey && key === " ") spec = [32,57,0];
  if (ctrlKey && !altKey && key === "[") spec = [219,26,27];
  if (/^[a-z]$/i.test(key) && (ctrlKey !== altKey) && !(ctrlKey && key.toLowerCase() === "c")) {
    const vk = key.toUpperCase().charCodeAt(0);
    spec = [vk,[30,48,46,32,18,33,34,35,23,36,37,38,50,49,24,25,16,19,31,20,22,47,17,45,21,44][vk-65],
      ctrlKey ? vk-64 : key.charCodeAt(0)];
  }
  if (!spec) return "";
  const [vk,scan,character,extended] = spec;
  const code = ctrlKey && key === "Backspace" ? 127 : ctrlKey && key === "Enter" ? 10 : character;
  const flags = (altKey ? 2 : 0) | (ctrlKey ? 8 : 0) | (shiftKey ? 16 : 0) |
    ((extended && event.location !== 3) || event.code === "NumpadEnter" ? 256 : 0);
  const prefix = "\x1b[" + [vk,scan,code].join(";");
  return prefix + ";1;" + flags + ";1_" + prefix + ";0;" + flags + ";1_";
}

// Decide on mouse-down. A VT app may change mouse mode before contextmenu fires.
function installConsoleRightClick({term, host}, copy, paste) {
  host.addEventListener("mousedown", event => {
    if (event.button !== 2) return;
    const reading = event.target.closest(".term-readback");
    if (!reading && !event.shiftKey && term.modes.mouseTrackingMode !== "none") return;
    event.preventDefault();
    event.stopPropagation();
    // Read-only transcripts allow copying but never paste into the shell behind them.
    if (reading && !event.target.closest(".term-turns")) return;
    if (!copy(event.shiftKey) && !reading) paste();
  }, true);
  host.addEventListener("contextmenu", event => {
    event.preventDefault();
    event.stopPropagation();
  }, true);
}

// A PTY can outlive both the web service and its Stop hook. Verify only
// observed busy -> quiet transitions, never an old reply on initial load.
function terminalReplyTracker(call, refresh) {
  const jobs = new Map(), unread = new Set();
  const storage = "terminal-unread";
  try {
    const saved = JSON.parse(sessionStorage.getItem(storage));
    if (Array.isArray(saved)) for (const id of saved) unread.add(id);
  } catch {}
  function save() {
    try { sessionStorage.setItem(storage, JSON.stringify([...unread])); } catch {}
  }
  function clear(id) {
    if (unread.delete(id)) save();
    clearTimeout(jobs.get(id)?.timer);
    jobs.delete(id);
  }
  async function read(job) {
    try {
      const result = await call("previous-prompt", {id:job.id, latest:true, statusOnly:true, since:job.since});
      if ("outcome" in result) return result;
      // Live services predating statusOnly return the last public turn.
      // Compare keys and answer fingerprints only, without saving chat text.
      if (result.key) {
        const bytes = new TextEncoder().encode(result.answer?.trim() || "");
        const digest = bytes.length ? await crypto.subtle.digest("SHA-256", bytes) : null;
        return {key:result.key, previous:result.previous?.key, digest:digest && String(new Uint8Array(digest))};
      }
    } catch {}
    return {};
  }
  async function verify(job, attempt = 0) {
    const valid = () => jobs.get(job.id) === job && job.quiet === attempt;
    if (!valid()) return;
    const [before, after] = await Promise.all([job.initial, read(job)]);
    if (!valid()) return;
    const changed = before.key && after.digest && (after.previous === before.key ||
      (after.key === before.key && after.digest !== before.digest));
    if (after.outcome === "done" || changed) {
      jobs.delete(job.id);
      unread.add(job.id);
      save();
      refresh(job.id);
    } else if (after.outcome === "idle" || attempt >= 3) {
      jobs.delete(job.id);
    } else {
      job.quiet++;
      job.timer = setTimeout(() => verify(job, attempt+1), [1000, 2500, 5000][attempt]);
    }
  }
  function sync(rows) {
    const live = new Set();
    for (const row of rows) {
      if (row.closed || !["codex","claude"].includes(row.agent)) continue;
      const {id} = row;
      live.add(id);
      const busy = ["working","attention"].includes(windowPhase(row));
      let job = jobs.get(id);
      if (busy) {
        if (!job || job.quiet != null) {
          clear(id);
          job = {id, since:Date.now(), hook:row.workAt};
          jobs.set(id, job);
          job.initial = read(job);
        }
      } else if (hasWindowReply(row) || (job && row.workAt !== job.hook)) {
        clear(id);
      } else if (job && job.quiet == null) {
        job.quiet = 0;
        job.timer = setTimeout(() => verify(job), 350);
      }
      if (unread.has(id)) decorate(row);
    }
    for (const id of [...jobs.keys(), ...unread]) if (!live.has(id)) clear(id);
  }
  function decorate(row) {
    Object.assign(row, {transcriptReply:true, unreadReply:true, workState:"done"});
  }
  return {sync, clear, decorate};
}

const terminalDesk = (() => {
  const panel = $("#terminal-workspace");
  const panes = $("#term-panes"), list = $("#term-list"), filter = $("#term-filter");
  const showRunning = $("#term-running"), showClosed = $("#term-closed");
  const effects = $("#term-effects"), switchCue = $("#term-switch-cue");
  const railGrip = $("#term-rail-resize");
  const tabs = $("#term-tabs");
  const picker = $("#term-picker");
  const find = $("#term-find"), findInput = $("input", find);
  const rename = $("#term-name");
  let avatarEditor;
  const layoutSizes = {single: 1, columns: 2, rows: 2, grid: 4};
  const engines = new Map();
  const theme = {
    background:"#0c0c0c00", foreground:"#cccccc", cursor:"#ffffff", cursorAccent:"#0c0c0c",
    selectionBackground:"#ffffff4d", black:"#0c0c0c", red:"#c50f1f", green:"#13a10e", yellow:"#c19c00",
    blue:"#0037da", magenta:"#881798", cyan:"#3a96dd", white:"#cccccc", brightBlack:"#767676",
    brightRed:"#e74856", brightGreen:"#16c60c", brightYellow:"#f9f1a5", brightBlue:"#3b78ff",
    brightMagenta:"#b4009e", brightCyan:"#61d6d6", brightWhite:"#f2f2f2",
  };
  const menu = $("#term-menu"), argsDialog = $("#term-args"), argsValue = $("#term-args-value");
  let order = {}, draggingRow, groupRows = {};
  let railWidth = 0, reveal = "", menuAnchor;
  const recordKey = row => row.recordId || row.id;
  const directory = row => row.agentCwd || row.cwd || "";
  const entryFor = id => rowFor(id) || nativeRows.find(row => row.id === id);
  let sessions = [], nativeRows = [], active = "", visible = [], layout = "single", maximized = false;
  let rail = true, zoom = 100, splitX = 50, splitY = 50, storageKey, loading, starting = false;
  let controller, scheduled, version = -1, connected = true, preferredSlot = -1, lastList = "";
  let lastTabs = "", selectedTab = "", loaded = false, rendererReady = false;
  const call = (operation, data = {}, signal) => request("terminal", {operation, ...data}, signal);
  const current = () => tab === "terminals";
  const rowFor = id => sessions.find(row => row.id === id);
  const replies = terminalReplyTracker(call, id => {
    const row = rowFor(id);
    if (!row || row.closed) return;
    replies.decorate(row);
    updateStatus();
  });
  const fileLabel = file => file.split(/[\\/]/).at(-1).replace(/^startWtByProxy-/i, "").replace(/\.bat$/i, "");
  const label = row => row.alias || (directRecord(row.file) && (!row.title || row.title === fileLabel(row.file)) ?
    (directory(row).split(/[\\/]/).filter(Boolean).at(-1) || agentName(row)) : row.title || fileLabel(row.file));
  const agentName = row => AGENT_NAMES[row.agent] || row.agent || "";
  function identity(row) {
    const symbol = scriptWindows.windowSymbol(row);
    return `<span class="term-identity">${symbol ? `<span class="term-avatar">${symbol}</span>` : ""}</span>`;
  }
  function titleLogo(row) {
    return `<span class="term-title-logo" role="img" aria-label="${escapeHtml(agentName(row))}">${agentLogo(row.agent) || icon("terminal")}</span>`;
  }
  const match = (text, query) => query.trim().toLowerCase().split(/\s+/).every(word => text.toLowerCase().includes(word));
  const report = error => toast(errorText(error), true);
  const clamp = (value, lower, upper) => Math.min(upper, Math.max(lower, value));
  const font = () => Math.round(16 * zoom / 100);
  const displayed = () => maximized ? [active] : visible.slice(0, layoutSizes[layout]);

  let scopeValue = "", phaseFilter = "", pinned = new Set(), choiceKey = "", usageKey = "";
  const scopeSelect = $("#term-scope");
  function populateScopes() {
    const key = JSON.stringify([language,state.revision,state.nodeDisplay?.version,scopeValue]);
    if (key === choiceKey) return;
    choiceKey = key;
    Array.from(scopeSelect.options).forEach(o=>o.remove());
    const add = (label,value,graphic="",detail="") => {
      const option = new Option(label,value);
      if(graphic && supportsOptionGraphics(scopeSelect)) setOptionGraphic(option,graphic,detail);
      scopeSelect.append(option);
    };
    scopeSelect.setAttribute("aria-label",t("allScopes"));
    add(t("allScopes"),"");
    for (const agent of new Set(state.agentEnvironments.map(e=>e.agent)))
      add(AGENT_NAMES[agent] || agent,"agent:"+agent,agentLogo(agent));
    for (const node of catalog().nodes.values())
      add([node.host,node.note].filter(Boolean).join(" · "),"node:"+node.id,addressFlag(node.network.region));
    for (const env of state.agentEnvironments)
      add(environmentName(env),"env:"+env.id,agentLogo(env.agent),environmentDirectory(env));
    scopeSelect.value = scopeValue;
    if (scopeSelect.selectedIndex < 0) scopeSelect.value = scopeValue = "";
    $$(".test-exit-flag", scopeSelect).forEach(positionExitFlag);
  }
  function matchesScope(env,key) {
    return !key || "env:"+env?.id===key || "node:"+env?.node?.id===key || "agent:"+env?.agent===key;
  }
  function uniqueRows() {
    return [...new Map([...nativeRows,...sessions].map(r=>[recordKey(r),r])).values()];
  }
  function related(key) {
    const {links} = catalog();
    return uniqueRows().filter(r=>matchesScope(links.get(scriptWindowKey(r.file)),key));
  }
  function summary() {
    if (!state || !messages) return;
    const rows = uniqueRows(), live = rows.filter(r=>!r.closed);
    const groups = {working:0,attention:0,done:0,unknown:0,idle:0};
    for (const r of live) {
      const p = sessionState(r);
      if (p in groups) groups[p]++;
      if (p !== "done" && hasWindowReply(r)) groups.done++;
    }
    const chip = (type,n,sidebar=false) => '<button type="button" data-phase="'+type+'" aria-pressed="'+
      (!sidebar && type===phaseFilter)+'"'+tooltipAttributes(t(sidebar && ["attention","done"].includes(type) ?
        (type==="done"?"jumpUnread":"jumpAttention") : "phase."+type))+'><i></i><span>'+t("phase."+type)+'</span><b>'+n+'</b></button>';
    for (const [selector,sidebar] of [["#task-overview",true],["#term-phases",false]]) {
      const el = $(selector);
      const html = Object.entries(groups).filter(([k,n])=>sidebar ? n && k!=="idle" :
        k!=="unknown" || n || phaseFilter===k).map(([k,n])=>chip(k,n,sidebar)).join("");
      if (el._html !== html) {el.innerHTML = html; el._html = html;}
    }
    $("#minimize-terminals").classList.toggle("hidden", !nativeRows.some(r=>!r.closed));
    const sig = JSON.stringify(rows.map(r=>[recordKey(r),r.closed,r.file]));
    if (sig!==usageKey) { usageKey=sig; updateUsage(); }
  }
  function desk() {
    if (!current()) {history.pushState(null,"",TAB_HASHES.terminals); navigateToLocation();}
    rail=true;
    document.body.classList.remove("term-focus");
    $("#terminal-workspace").classList.remove("rail-off");
  }
  function fromResource(key,create) {
    if (create) {
      const [type,...value]=key.split(":");
      const preset=type==="env" ? {environmentId:value.join(":")} :
        {entryKey:state.entries.find(e=>e.nodeId===value.join(":") && e.launchKey)?.launchKey};
      pick(-1,preset);
    } else {
      scopeValue=key;phaseFilter="";filter.value="";showRunning.checked=showClosed.checked=true;
      desk();populateScopes();summary();drawList();remember();list.scrollTop=0;
    }
  }
  let lastJump="";
  $("#task-overview").onclick = e=>{
    const type=e.target.closest("[data-phase]")?.dataset.phase;
    if (!type) return;
    const candidates=uniqueRows().filter(r=>!r.closed && (type==="done"?hasWindowReply(r):sessionState(r)===type));
    if (!candidates.length) return;
    const target=candidates[(candidates.findIndex(r=>r.id===lastJump)+1)%candidates.length];
    lastJump=target.id;
    fromResource("",false);
    if (type==="attention" || type==="done") {
      if(rowFor(target.id)) choose(target.id);
      else request("agent-script",{operation:type==="done"?"view-window-reply":"focus-window",id:target.id,workAt:target.workAt}).catch(report);
      $$(".term-record",list).find(r=>r.dataset.record===target.id)?.scrollIntoView({block:"nearest"});
    } else { phaseFilter=type; summary(); drawList(); remember(); }
  };
  $("#term-phases").onclick=e=>{
    const type=e.target.closest("[data-phase]")?.dataset.phase;
    if(!type) return;
    phaseFilter=phaseFilter===type?"":type;
    if(phaseFilter)showRunning.checked=true;
    summary();drawList();remember();
  };
  scopeSelect.onchange=()=>{scopeValue=scopeSelect.value; drawList(); remember();};
  function reopen(id) {
    const row=entryFor(id);
    if (!row?.closed) return toast(t("error.terminal_record_changed"),true);
    if(row.runtime || rowFor(id)) return visit(row.id);
    action({dataset:{term:"restore",id}}).catch(report);
  }

  function watermarkControl(input, step, render) {
    const [minus, plus] = $$("button", input.parentElement);
    const initial = Number(input.defaultValue);
    const min = input.min === "" ? -Infinity : Number(input.min);
    const max = input.max === "" ? Infinity : Number(input.max);
    let value = initial;
    function set(next, save = true) {
      if (!Number.isFinite(next)) return;
      value = clamp(input.step === "any" ? next : Math.round(next), min, max);
      if (input.valueAsNumber !== value) input.value = value;
      minus.disabled = value === min;
      plus.disabled = value === max;
      render(value);
      if (save) remember();
    }
    minus.onclick = () => set(value - step);
    plus.onclick = () => set(value + step);
    input.oninput = () => set(input.valueAsNumber);
    input.onblur = () => { input.value = value; };
    input.ondblclick = () => { set(initial); input.select(); };
    input.onkeydown = event => {
      if (event.key === "Enter") input.blur();
      if (event.key === "ArrowUp" || event.key === "ArrowDown") {
        event.preventDefault();
        set(value + (event.key === "ArrowUp" ? step : -step));
      }
    };
    return {
      get value() { return value; },
      restore(saved) { set(Number.isFinite(saved) ? saved : initial, false); }
    };
  }

  const watermarkOpacity = watermarkControl($("#term-watermark-opacity"), 1, percent => {
    panes.classList.toggle("watermark-off", percent === 0);
    panes.style.setProperty("--watermark-opacity", percent / 100);
  });
  const watermarkSize = watermarkControl($("#term-watermark-size"), 10, percent => {
    // Keep the entered value, but don't flip the title upside down below zero.
    panes.style.setProperty("--watermark-scale", percent > 0 ? percent / 100 : 0);
  });

  function remember() {
    if (storageKey) localStorage.setItem(storageKey, JSON.stringify({
      active, visible, layout, rail, zoom, splitX, splitY, order, query: filter.value,
      scopeValue, phaseFilter, pinned:[...pinned],
      watermarkOpacity:watermarkOpacity.value, watermarkSize:watermarkSize.value, switchCue:switchCue.checked,
      railWidth, listVersion:5, running:showRunning.checked, closed:showClosed.checked,
    }));
  }

  function restore() {
    storageKey = "terminal-desk:" + state.configPath;
    let saved;
    try { saved = JSON.parse(localStorage.getItem(storageKey)); } catch {}
    const legacyOpacity = {off:0, light:8, strong:16}[saved?.watermark];
    watermarkOpacity.restore(saved?.watermarkOpacity ?? legacyOpacity);
    watermarkSize.restore(saved?.watermarkSize);
    switchCue.checked = saved?.switchCue !== false;
    if (!saved || typeof saved !== "object") return;
    if (Object.hasOwn(layoutSizes, saved.layout)) layout = saved.layout;
    if (Array.isArray(saved.visible)) visible = [...new Set(saved.visible)].slice(0, 4);
    order = saved.order || {};
    pinned = new Set(Array.isArray(saved.pinned)?saved.pinned:[]);
    scopeValue = saved.scopeValue || "";
    phaseFilter = ["working","done","attention","idle","unknown"].includes(saved.phaseFilter)?saved.phaseFilter:"";
    active = saved.active || "";
    rail = saved.rail !== false;
    railWidth = Number(saved.railWidth) || 0;
    showRunning.checked = ![4,5].includes(saved.listVersion) || saved.running !== false;
    showClosed.checked = ![4,5].includes(saved.listVersion) || saved.closed !== false;
    if (!showRunning.checked && !showClosed.checked && saved.listVersion === 4) showRunning.checked = true;
    filter.value = typeof saved.query === "string" ? saved.query : "";
    zoom = clamp(Number(saved.zoom) || 100, 60, 200);
    splitX = clamp(Number(saved.splitX) || 50, 18, 82);
    splitY = clamp(Number(saved.splitY) || 50, 18, 82);
  }

  function loadEngine() {
    if (!loading) {
      const names = ["xterm", "addon-fit", "addon-unicode11", "addon-search", "addon-serialize", "addon-webgl"];
      const scripts = names.map(name => new Promise((resolve, reject) => {
        const script = document.createElement("script");
        script.src = "/static/vendor/xterm/" + name + ".js";
        script.onload = resolve;
        script.onerror = () => reject(new Error(name));
        document.head.append(script);
      }));
      loading = Promise.all([...scripts, document.fonts.load('16px "Cascadia Mono"').catch(() => {})])
        .then(() => { rendererReady = true; })
        .catch(error => { loading = null; throw error; });
    }
    return loading;
  }

  const directRecord = file => scriptWindowKey(file).startsWith("startwtbyproxybat/desk-");
  // Legacy links only supply metadata for records with custom launchers.
  function catalog() {
    const nodes = new Map(), links = new Map();
    const records = [...sessions,...nativeRows];
    const legacy = new Set(records.filter(row=>!directRecord(row.file)).map(row=>scriptWindowKey(row.file)));
    const pairs = legacy.size ? nodeScriptPairs() : new Map();
    for (const [host, variants] of orderedNodeVariants()) {
      const network = fastestSocks(variants.flatMap(v => v.entries.map(entry => readTestResult(entry.id))));
      for (const {node:source,entries} of variants) {
        const node = {host:source.host, id:source.id, note:source.note, envs:new Map(), network};
        nodes.set(source.id, node);
        for (const entry of entries) for (const {path, environment} of pairs.get(entry.id) || []) {
          const key = scriptWindowKey(path);
          if (!legacy.has(key) || links.has(key)) continue;
          const agent = environment?.agent || entry.agentScriptAgents?.[path];
          const id = environment?.id || "file:" + key;
          if (!node.envs.has(id)) node.envs.set(id, {
            key:JSON.stringify([host,id]), agent, node, rows:[], id:environment?.id,
            name:environment ? environmentName(environment) : AGENT_NAMES[agent] || fileLabel(path),
            directory:environment ? environmentDirectory(environment) : "", note:environment?.note,
          });
          const env = node.envs.get(id);
          links.set(key, env);
        }
      }
    }
    // Direct sessions use a stable node/entry key and an environment ID.
    // Only materialize combinations that actually have terminal records.
    for (const row of records) {
      const key = scriptWindowKey(row.file);
      if (!directRecord(key) || links.has(key)) continue;
      const [,entryKey,envId] = key.split("/").at(-1).split("-");
      const entry = state.entries.find(e=>e.launchKey === entryKey);
      const node = nodes.get(entry?.nodeId);
      const env = state.agentEnvironments?.find(e=>e.id === envId);
      if (!node || !env) continue;
      if (!node.envs.has(envId)) node.envs.set(envId, {
        key:JSON.stringify([node.id,envId]), node, agent:env.agent, rows:[], id:envId,
        name:environmentName(env),directory:environmentDirectory(env),note:env.note,
      });
      links.set(key,node.envs.get(envId));
    }
    return {nodes, links};
  }

  const envText = env => [env.node.host, env.node.note, env.name, env.note, env.directory,
    env.node.network?.place, env.node.network?.carrier, env.node.network?.latency,
    env.agent, AGENT_NAMES[env.agent]].join(" ");
  const direct = $("#term-direct"), nodeChoice = $("#term-node"), environmentChoice = $("#term-environment");
  const cwd = $("#term-cwd"), childName = $("#term-child-name"), child = $("#term-child");
  const plan = $("#term-plan"), directError = $(".form-error",direct);
  const launchButtons = [$("#term-embedded"),$("#term-external")];
  let folderTicket = 0, folderTimer, checkedFolder, launchRevision, launching = false;
  const recentKey = () => "terminal-launch:" + state.configPath;
  function recentLaunch() {
    try { return JSON.parse(localStorage.getItem(recentKey())) || {}; } catch { return {}; }
  }

  function populateDirect(preset) {
    const previous = {...recentLaunch(),...preset};
    launchRevision = state.revision;
    const activeRow = rowFor(active);
    const currentEnv = activeRow && catalog().links.get(scriptWindowKey(activeRow.file));
    const {nodes} = catalog();
    for (const select of [nodeChoice,environmentChoice]) Array.from(select.options).forEach(o=>o.remove());
    const choices = [];
    for (const node of [...nodes.values()].reverse()) {
      const entries = state.entries.filter(e => e.nodeId === node.id && e.launchKey);
      for (const entry of entries.length ? entries : [null]) {
        const detail = entry ? [node.network.latency,node.network.place,node.network.carrier,
          entries.length > 1 && entry.localHost+" · "+entry.socksPort+" / "+entry.httpPort].filter(Boolean).join(" · ") :
          t("termMissingPorts");
        const rich = supportsOptionGraphics(nodeChoice);
        const name = [node.host,node.note,!rich && detail].filter(Boolean).join(" · ");
        const opt = new Option(name, entry?.launchKey || "");
        opt.disabled = !entry;
        if (rich) setOptionGraphic(opt, addressFlag(node.network.region), detail);
        if (entry) choices.push(entry);
        nodeChoice.append(opt);
      }
    }
    const defaultEntry = choices.find(e=>e.launchKey === previous.entryKey) ||
      choices.find(e=>e.nodeId === currentEnv?.node.id) || (choices.length === 1 && choices[0]);
    if (!defaultEntry) nodeChoice.insertBefore(new Option(t("termPickNode"),""),nodeChoice.options[0] || null);
    nodeChoice.value = defaultEntry?.launchKey || "";
    const environments = state.agentEnvironments || [];
    const available = environments.filter(e => e.available);
    const selected = available.find(e=>e.id === previous.environmentId) ||
      available.find(e=>e.id === currentEnv?.id) || (available.length === 1 && available[0]);
    if (!selected) environmentChoice.append(new Option(t("selectAgentEnvironment"),""));
    for (const env of environments) {
      const rich = supportsOptionGraphics(environmentChoice);
      const detail = environmentDirectory(env);
      const name = [environmentName(env),AGENT_NAMES[env.agent],env.note,!rich && detail].filter(Boolean).join(" · ");
      const opt = new Option(name, env.id);
      opt.disabled = !env.available;
      if (rich) setOptionGraphic(opt,agentLogo(env.agent),detail);
      environmentChoice.append(opt);
    }
    environmentChoice.value = selected?.id || "";
    const paths = [...new Set([...(previous.paths || []), ...sessions.map(directory),...nativeRows.map(directory),
      state.terminalDirectory].filter(Boolean))];
    $("#term-recent-folders").replaceChildren(...paths.slice(0,15).map(path=>new Option(path,path)));
    cwd.value = paths[0] || "";
    childName.value = "";
    childName.classList.add("hidden");
    child.setAttribute("aria-pressed","false");
    setLabel(child,t("termSubfolder"));
    directError.textContent = !choices.length ? t("termNeedEntry") : !available.length ? t("termNeedEnvironment") : "";
  }

  function workPath() {
    const parent = cwd.value.trim();
    if (childName.classList.contains("hidden")) return parent;
    if (!childName.value.trim() || /[\\/]/.test(childName.value.trim())) return "";
    return parent.replace(/[\\/]+$/, "") + "\\" + childName.value.trim();
  }
  function ready() {
    const disabled = launching || !checkedFolder || !nodeChoice.value || !environmentChoice.value;
    launchButtons.forEach(b => b.disabled = disabled);
  }
  function inspectFolder(delay = 180) {
    const ticket = ++folderTicket, path = workPath();
    clearTimeout(folderTimer);
    checkedFolder = null;
    ready();
    plan.classList.remove("create");
    if (!path) {
      plan.textContent = childName.classList.contains("hidden") ? t("termBrowse") : t("termFolderName");
      return;
    }
    plan.textContent = t("termCheckFolder");
    folderTimer = setTimeout(async () => {
      try {
        const result = await call("check-cwd",{cwd:path});
        if (ticket !== folderTicket || !picker.open) return;
        if (result.exists && !childName.classList.contains("hidden")) {
          plan.textContent = t("termFolderExists") + " · " + result.path;
          return;
        }
        checkedFolder = result;
        plan.classList.toggle("create",!result.exists);
        plan.textContent = result.exists ? "" : t("termWillCreate",{path:result.path});
        ready();
      } catch (err) {
        if (ticket === folderTicket) plan.textContent = errorText(err);
      }
    },delay);
  }
  direct.oninput = event => {
    directError.textContent = "";
    if (event.target === cwd || event.target === childName) inspectFolder();
    else ready();
  };
  direct.onchange = ready;
  child.onclick = () => {
    const adding = childName.classList.toggle("hidden") === false;
    child.setAttribute("aria-pressed",String(adding));
    setLabel(child,t(adding ? "termCancelFolder" : "termSubfolder"));
    childName.value = "";
    if (adding) childName.focus();
    inspectFolder(0);
  };
  $("#term-browse").onclick = async event => {
    const button = event.currentTarget;
    button.disabled = true;
    try {
      const result = await call("pick-cwd",{cwd:cwd.value,english:language==="en"});
      if (picker.open && result.path) {
        cwd.value = result.path;
        directError.textContent = "";
        inspectFolder(0);
        if (!childName.classList.contains("hidden")) childName.focus();
      }
    } catch (err) { directError.textContent = errorText(err); }
    finally { button.disabled = false; }
  };
  const newAlias = $("#term-new-alias");
  let draftAvatar = {};
  const selectedAgent = () => state.agentEnvironments?.find(e=>e.id === environmentChoice.value)?.agent || "";
  function previewIdentity() {
    $("#term-new-symbol").innerHTML = draftAvatar.emoji || draftAvatar.iconImage
      ? identity(draftAvatar) : agentLogo(selectedAgent()) || icon("terminal");
  }
  function newIdentity() {
    return {alias:newAlias.value.trim(), ...draftAvatar};
  }
  environmentChoice.addEventListener("change", previewIdentity);
  $("#term-new-avatar").onclick = () => editIdentity({...newIdentity(), agent:selectedAgent()});

  async function launchDirect(external) {
    if (launching || !checkedFolder || !nodeChoice.value || !environmentChoice.value) return;
    const settings = {...newIdentity(),entryKey:nodeChoice.value, environmentId:environmentChoice.value,
      cwd:checkedFolder.path,createDirectory:!checkedFolder.exists,revision:launchRevision};
    launching = true;
    directError.textContent = "";
    ready();
    picker.setAttribute("aria-busy","true");
    try {
      if (external) {
        const result = await call("start-wt",settings);
        if (result.managed === false) toast(t("agentWindowUnmanaged"));
        revealExternal("startWtByProxyBat/desk-"+settings.entryKey+"-"+settings.environmentId);
      } else await start(settings,preferredSlot);
      const paths = [...new Set([settings.cwd,...(recentLaunch().paths || [])])].slice(0,10);
      try { localStorage.setItem(recentKey(),JSON.stringify({entryKey:settings.entryKey, environmentId:settings.environmentId,paths})); } catch {}
      picker.close();
      if (!external) engines.get(active)?.term.focus();
    } catch (err) {
      directError.textContent = errorText(err);
      if (settings.createDirectory) inspectFolder(0);
    } finally { launching = false; picker.removeAttribute("aria-busy"); ready(); }
  }
  direct.onsubmit = event => { event.preventDefault(); launchDirect(false); };
  $("#term-external").onclick = () => launchDirect(true);
  picker.addEventListener("cancel", e => { if (launching) e.preventDefault(); });
  picker.addEventListener("close", () => { folderTicket++; clearTimeout(folderTimer); });
  function pick(slot = -1, preset = {}) {
    preferredSlot = slot;
    if (!state.terminalDirectory) return toast(t("agentEnvironmentRestart"),true);
    newAlias.value = "";
    draftAvatar = {};
    populateDirect(preset);
    previewIdentity();
    picker.showModal();
    $$(".test-exit-flag",picker).forEach(positionExitFlag);
    inspectFolder(0);
    (!nodeChoice.value ? nodeChoice : !environmentChoice.value ? environmentChoice : cwd).focus();
  }

  const phase = windowPhase;
  function status(row) {
    if (row.exit) return `<span class="term-status failed">${t("termFailure", {code:row.exit})}</span>`;
    if (row.exit != null) return `<span class="term-status exited">${t("termExited", {code: row.exit})}</span>`;
    const state = phase(row);
    return state ? `<span class="term-status ${state}">${t("windowTask." + state)}</span>` : "";
  }


  function exitTime(row) {
    return row.exitAt ? t("termExitTime", {time:new Date(row.exitAt).toLocaleString()}) : "";
  }

  const visibleFields = fields => fields.filter(([,value]) => value !== undefined && value !== null && value !== "");
  const fieldTip = fields => " data-tooltip-fields" + tooltipAttributes(JSON.stringify(visibleFields(fields)));
  const nodeField = node => [t("termNode"), node.host, null, null, node.network];
  const envDirectory = env => [t("environmentDirectory"), env.directory, env.id && {type:"environment", id:env.id}];
  const envField = env => [t("termEnv"), env.name, null, env.agent];
  const scriptField = file => directRecord(file) ? [] : [t("termScript"),scriptAbsolutePath(file),{type:"script",file}];
  function recordFields(row, op) {
    return [[t("agentWindowAlias"), row.alias], [t("termTitle"), row.title],
      [t("termType"), op === "restore" ? "" : t(op === "select" ? "termRunning" : "termExternal")],
      [t("termState"),sessionStateLabel(row)],
      [t("termCwd"), directory(row), {type:"cwd",id:recordKey(row)}], scriptField(row.file),
      [t("termArgs"), row.arguments], [t("termWhen"), row.exitAt ? new Date(row.exitAt).toLocaleString() : ""]];
  }

  function windowPreview(env, row, fields) {
    const root = $("#action-detail");
    const agent = env?.agent || row?.agent;
    const symbol = (row && scriptWindows.windowSymbol(row)) || agentLogo(agent) || icon("terminal");
    root.innerHTML = `<div class="term-launch-preview">
      <div class="term-preview-title"><span class="term-avatar">${symbol}</span>
        <strong>${escapeHtml(row ? label(row) : t("termNewWT"))}</strong></div>
      <div class="term-fields term-preview-target"></div>
      <div class="term-fields term-preview-command"></div>
    </div>`;
    const target = env ? [nodeField(env.node), [t("termNodeNote"),env.node.note],
      envField(env), [t("termEnvNote"),env.note], envDirectory(env)]
      : [[t("termNode"), t("termNoNode")], [t("termEnv"),t("termNoEnv"),null,agent]];
    renderDetailFields($(".term-preview-target",root), visibleFields(target));
    renderDetailFields($(".term-preview-command",root),visibleFields(fields));
  }

  function launchSummary(file, env, row = null) {
    const command = [scriptField(file)];
    if (row) {
      const cwd = row.cwd || "";
      const openCwd = {type:"cwd",id:recordKey(row)};
      if (row.agentCwd && row.agentCwd !== cwd) command.unshift([t("termAgentCwd"),row.agentCwd,openCwd]);
      command.unshift([t("termCwd"),cwd || t("termDefaultCwd"),cwd && directory(row) === cwd && openCwd]);
      command.push([t("termArgs"), row.arguments || t("termNoArgs")]);
    }
    windowPreview(env,row,command);
  }

  function removalPreview(row, env) {
    windowPreview(env,row,[
      [t("termState"),sessionStateLabel(row)],
      [t("termTitle"),row.alias && row.title !== row.alias ? row.title : ""],
      [t("termCwd"),directory(row),{type:"cwd",id:recordKey(row)}],
      scriptField(row.file),
    ]);
  }

  function confirmForget(row, afterDelete) {
    hideTooltip();
    const key = scriptWindowKey(row.file);
    const env = catalog().links.get(key);
    const warning = t(row.closed ? "forgetClosedWindowConfirm" : "forgetOpenWindowConfirm", {name:label(row)});
    openAction(t("forgetAgentWindow"), warning, async () => {
      const latest = nativeRows.find(item => item.id === row.id);
      const now = catalog().links.get(key);
      if (!latest || scriptWindowKey(latest.file) !== key || !!latest.closed !== !!row.closed ||
          now?.node.id !== env?.node.id || now?.id !== env?.id || now?.directory !== env?.directory) {
        throw Object.assign(new Error(), {code:"agent_window_record_unavailable"});
      }
      await request("agent-script", {operation:"forget-window", id:row.id, closedOnly:!!row.closed});
      afterDelete?.();
      toast(t("agentWindowForgotten"));
    }, true, "forgetAgentWindow");
    removalPreview(row,env);
  }

  function showDetails(row) {
    hideTooltip();
    const dialog = $("#term-details"), form = $("#term-details-form");
    const error = $(".form-error", form), submit = $("button[type=submit]",form);
    const file = scriptWindowKey(row.file);
    const env = catalog().links.get(file);
    const op = rowFor(row.id) ? "select" : row.closed ? "restore" : "native";
    renderDetailFields($("#term-session-fields"), visibleFields(recordFields(row,op)));
    const nodeBox = $(".term-detail-node",form), envBox = $(".term-detail-env",form);
    nodeBox.hidden = !env;
    envBox.hidden = !env;
    if (env) {
      renderDetailFields($(".term-fields",nodeBox), [nodeField(env.node)]);
      renderDetailFields($(".term-fields",envBox), visibleFields([envField(env),envDirectory(env)]));
    }
    const nodeInput = form.elements.nodeNote, envInput = form.elements.envNote;
    let nodeNote = env?.node.note || "", envNote = env?.note || "";
    nodeInput.value = nodeNote;
    envInput.value = envNote;
    envInput.closest("label").hidden = !env?.id;
    submit.hidden = !env;
    error.textContent = "";
    form.oninput = () => {
      submit.disabled = nodeInput.value === nodeNote && envInput.value === envNote;
    };
    form.oninput();
    form.onsubmit = async event => {
      event.preventDefault();
      if (submit.disabled || !env) return;
      submit.disabled = true;
      error.textContent = "";
      let nodeSaved = false;
      try {
        await withBusy(async () => {
          const recheck = () => {
            const now = catalog().links.get(file);
            if (!now || now.node.id !== env.node.id || now.id !== env.id ||
                (now.node.note || "") !== nodeNote || (now.note || "") !== envNote) {
              throw Object.assign(new Error(), {code:"stale_config"});
            }
          };
          recheck();
          if (nodeInput.value !== nodeNote) {
            await saved("save-note", {id:env.node.id, note:nodeInput.value}, true);
            nodeNote = nodeInput.value = catalog().links.get(file)?.node.note || "";
            nodeSaved = true;
          }
          if (env.id && envInput.value !== envNote) {
            recheck();
            await saveEnvironmentNote({id:env.id, note:envInput.value}, true);
          }
        });
        dialog.close();
        toast(t("noteSaved"));
      } catch (err) {
        error.textContent = (nodeSaved ? t("termPartSaved") + " " : "") + errorText(err);
        form.oninput();
      } finally {
        drawList();
      }
    };
    dialog.showModal();
    $(".term-details-body",form).scrollTop = 0;
  }

  function recordView({row,op,env}) {
    const path = directory(row);
    const metrics = nodeMetrics(env.node.network, env.node.network?.city);
    const profile = `<span class="term-profile">${agentLogo(env.agent) || icon("terminal")}
      <span dir="rtl"><bdi dir="ltr">${escapeHtml(env.name)}</bdi></span></span>`;
    const selected = op === "select" && row.id === active;
    const shortcut = (action, glyph, text) => `<button type="button" data-term="${action}" data-id="${row.id}"
      aria-label="${escapeHtml(t(text))}"${tooltipAttributes(t(text))}>${icon(glyph)}</button>`;
    const buttons = op === "restore" ? shortcut("restore-wt","terminal","termResumeWT")
      : row.exit ? shortcut("restart","refresh","termRestart") : "";
    const symbol = scriptWindows.windowSymbol(row) || agentLogo(env.agent || row.agent) || icon("terminal");
    const kind = t(op === "select" ? "termRunning" : op === "native" ? "termExternal" : "termRestore");
    return `<div class="term-record${selected ? " picked" : ""}" draggable="true"
        data-record="${row.id}" data-key="${recordKey(row)}" data-group="records">
      <button type="button" data-term="${op}" data-id="${row.id}" aria-pressed="${selected}">
        ${signal(row,symbol,kind)}
        <span class="term-list-text">
          <span class="term-line">${pinned.has(recordKey(row)) ? icon("pin") : ""}<strong>${escapeHtml(label(row))}</strong>${op === "native" ? '<span class="term-wt">WT</span>' : ""}${metrics}</span>
          <span class="term-meta">${profile}<span class="term-address">${env.node.id ? addressFlag(env.node.network.region) : ""}
            <span>${escapeHtml(env.node.host)}</span></span></span>
          <span class="term-path">${icon("folder")}<small dir="rtl"><bdi dir="ltr">${escapeHtml(path || t("termAwaitCwd"))}</bdi></small></span>
        </span></button>
      <div class="term-shortcuts">${buttons}${shortcut("details","info","termDetails")}${shortcut("menu","grip","termMenu")}</div></div>`;
  }

  function signal(row, symbol, kind) {
    const task = sessionState(row);
    const unread = hasWindowReply(row);
    const description = task === "closed" ? kind : kind + " · " + sessionStateLabel(row);
    return `<span class="term-signal" data-state="${task}" role="img" aria-label="${escapeHtml(description + (unread ? " · " + t("taskbarUnread") : ""))}">
      <span class="term-avatar">${symbol}</span>${task === "closed" ? icon("powerOff") : ""}
      ${unread ? '<span class="term-unread" aria-hidden="true"></span>' : ""}
    </span>`;
  }

  function sessionState(row) {
    if (row.exit) return "failed";
    if (row.closed) return "closed";
    return Object.hasOwn(taskIcons,phase(row)) ? phase(row) : "idle";
  }

  function sessionStateLabel(row) {
    const state = sessionState(row);
    if (state === "failed") return t("termFailure",{code:row.exit});
    if (state === "closed") return t("termRestore");
    return state === "idle" ? t("termIdle") : t("windowTask." + state);
  }

  function ordered(group, items, key, fallback = []) {
    const saved = Array.isArray(order[group]) ? order[group] : fallback;
    const rank = new Map(saved.map((id,i) => [id,i]));
    items.sort((a,b) => (rank.get(key(a)) ?? Infinity) - (rank.get(key(b)) ?? Infinity));
    groupRows[group] = items.map(key);
    return items;
  }

  function sessionList({nodes, links}) {
    const occupied = new Set(sessions.filter(row => row.exit !== 0).map(recordKey));
    for (const row of nativeRows) if (!row.closed) occupied.add(row.id);
    const add = (row, op) => {
      const key = scriptWindowKey(row.file);
      let env = links.get(key);
      if (!env) {
        // An active or archived session may outlive its script. Never guess a different launcher.
        const id = "orphan";
        if (!nodes.has(id)) nodes.set(id, {key:id, host:t("termNoNode"), envs:new Map(), entries:[]});
        const node = nodes.get(id);
        if (!node.envs.has(key)) node.envs.set(key, {key:"orphan:"+key, node, agent:row.agent,
          name:directRecord(row.file) ? t("termNoEnv") : fileLabel(row.file) || t("termNoEnv"), rows:[]});
        env = node.envs.get(key);
      }
      const text = [envText(env),row.file,row.alias,row.title,row.cwd,row.agentCwd,row.agent,row.emoji,agentName(row)].join(" ");
      if (op === "select" && row.id === reveal) {
        showRunning.checked = true;
        if (!match(text,filter.value)) filter.value = "";
      }
      env.rows.push({row, op, text});
    };
    for (const row of sessions) if (row.exit !== 0) add(row, "select");
    for (const row of nativeRows) {
      if (!row.closed) add(row,"native");
      else if (row.agent && !occupied.has(row.id)) add(row,"restore");
    }
    const query = filter.value.trim();
    const rows = [], previous = [];
    for (const node of nodes.values()) {
      for (const env of node.envs.values()) {
        if (Array.isArray(order[env.key])) previous.push(...order[env.key]);
        for (const item of env.rows) {
          if (!(item.op === "restore" ? showClosed : showRunning).checked) continue;
          if (!matchesScope(env,scopeValue)) continue;
          if (phaseFilter && !(phaseFilter==="done" ? hasWindowReply(item.row) : sessionState(item.row)===phaseFilter)) continue;
          if (match(item.text,query)) rows.push({...item,env});
        }
      }
    }
    groupRows = {};
    const legacy = [previous,order.select,order.native,order.restore].filter(Array.isArray).flat();
    rows.sort((a,b) => Number(a.op === "restore") - Number(b.op === "restore"));
    const parts = ordered("records",rows,e => recordKey(e.row),legacy)
      .sort((a,b)=>Number(pinned.has(recordKey(b.row)))-Number(pinned.has(recordKey(a.row)))).map(recordView);
    $("#term-total").textContent = rows.length;
    return parts.join("") || `<p>${t(!showRunning.checked && !showClosed.checked ? "termPickStatus" : "termNoResults")}</p>`;
  }

  function drawList(context) {
    if (!current() || draggingRow) return;
    const content = sessionList(context || catalog());
    if (content !== lastList) {
      lastList = content;
      const focused = list.contains(document.activeElement) ? document.activeElement.dataset : null;
      const scroll = list.scrollTop;
      if ($("[aria-describedby=tooltip]",list) && !$("#tooltip:is(:hover,:focus-within)")) hideTooltip();
      list.innerHTML = content;
      $$(".test-exit-flag", list).forEach(positionExitFlag);
      list.scrollTop = scroll;
      if (focused) $$("button",list).find(b => b.dataset.term === focused.term &&
        b.dataset.id === focused.id)?.focus({preventScroll:true});
    }
    if (reveal) {
      $(".picked",list)?.scrollIntoView({block:"nearest"});
      reveal = "";
      remember();
    }
  }

  function drawTabs() {
    const html = sessions.length < 2 ? "" : sessions.map(row => {
      const symbol = scriptWindows.windowSymbol(row);
      const avatar = signal(row,symbol || agentLogo(row.agent) || icon("terminal"),agentName(row));
      return `<button type="button" data-term="select" data-id="${row.id}" aria-pressed="${row.id === active}">
        ${avatar}<span class="term-tab-text">${escapeHtml(label(row))}</span>${symbol ? titleLogo(row) : ""}</button>`;
    }).join("");
    if (html === lastTabs) return;
    lastTabs = html;
    tabs.innerHTML = html;
    if (selectedTab !== active) {
      selectedTab = active;
      $("[aria-pressed=true]", tabs)?.scrollIntoView({block:"nearest", inline:"nearest"});
    }
  }

  function panePortrait(row, symbol = scriptWindows.windowSymbol(row)) {
    return `<span class="term-portrait">${symbol || agentLogo(row.agent) || icon("terminal")}</span>`;
  }
  function paneIdentity(row, env) {
    const symbol = scriptWindows.windowSymbol(row);
    const name = label(row);
    const host = env?.node?.host;
    const agent = agentName(row);
    return `${panePortrait(row,symbol)}
      <strong class="term-caption"${tooltipAttributes(row.title && row.title !== name ? name+" · "+row.title : name)}>${escapeHtml(name)}</strong>
      <span class="term-agent">${symbol ? titleLogo(row) : ""}<span>${escapeHtml(agent)}</span></span>
      ${env?.name ? `<span class="term-environment"${tooltipAttributes(env.directory || env.name)}>${escapeHtml(env.name)}</span>` : ""}
      ${host ? `<span class="term-node-address"${tooltipAttributes([host,env.node.note].filter(Boolean).join(" · "))}>
        ${addressFlag(env.node.network?.region)}<span>${escapeHtml(host)}</span></span>` : ""}`;
  }

  // Keep the cue outside xterm's buffer: it must never consume clicks, get
  // serialized into scrollback or resize the running program.
  let previousPane = "", cue;
  function dismissPaneCue(immediate = false) {
    if (!cue) return;
    const {layer, motion} = cue;
    if (!immediate && layer.isConnected && motion.playState === "running") {
      if (cue.fading) return;
      const opacity = getComputedStyle(layer).opacity;
      motion.cancel();
      cue.fading = true;
      cue.motion = layer.animate([{opacity}, {opacity:0}], {duration:110,fill:"both"});
      cue.motion.onfinish = () => { if (cue?.layer === layer) dismissPaneCue(true); };
      return;
    }
    cue = null;
    motion.cancel();
    layer.remove();
  }

  function showPaneCue(box, row, env) {
    dismissPaneCue(true);
    const layer = document.createElement("div");
    layer.className = "term-switch-cue";
    layer.setAttribute("aria-hidden", "true");
    const symbol = scriptWindows.windowSymbol(row);
    layer.innerHTML = `<div class="term-switch-card">
      ${panePortrait(row,symbol)}
      <strong>${escapeHtml(label(row))}</strong>
      <span class="term-switch-env">${symbol ? agentLogo(row.agent) : ""}${escapeHtml(agentName(row))}
        ${env?.name ? "<span>· " + escapeHtml(env.name) + "</span>" : ""}</span>
    </div>`;
    box.append(layer);
    const motion = layer.animate([{opacity:0}, {opacity:1,offset:.09}, {opacity:1,offset:.39}, {opacity:0}],
      {duration:1650,fill:"both"});
    cue = {layer,motion};
    motion.onfinish = () => { if (cue?.motion === motion) dismissPaneCue(true); };
  }

  for (const event of ["keydown","beforeinput","compositionstart","paste"]) {
    panes.addEventListener(event, () => dismissPaneCue(), true);
  }

  function updateStatus() {
    summary();
    if (!workbenchStopped && !workbenchFailures) taskbarStatus.update([...nativeRows, ...sessions]);
    if (tab === "wtHistory") wtHistory.sync();
    if (!current()) return;
    const context = catalog();
    drawList(context);
    drawTabs();
    for (const box of $$(".term-box[data-id]", panes)) {
      const row = rowFor(box.dataset.id);
      if (!row) continue;
      const env = context.links.get(scriptWindowKey(row.file));
      const target = $(".term-target",box);
      const markup = paneIdentity(row,env);
      if (target._html !== markup) {
        target._html = markup;
        target.innerHTML = markup;
        $(".term-watermark",box).innerHTML = `${panePortrait(row)}<strong>${escapeHtml(label(row))}</strong>`;
        $$(".test-exit-flag",target).forEach(positionExitFlag);
      }
      if (row.id === active && previousPane !== active) {
        if (switchCue.checked && previousPane && !row.closed) showPaneCue(box,row,env);
        else dismissPaneCue(true);
        previousPane = active;
      }
      $(".term-state", box).innerHTML = status(row) + (row.exit ? " <span>" + escapeHtml(exitTime(row)) + "</span>" : "");
      $(".term-state", box).dataset.tooltip = exitTime(row);
      $("[data-term=restart]",box).hidden = !row.exit;
      box.classList.toggle("selected", row.id === active);
      const close = $("[data-term=end]", box);
      close.dataset.tooltip = t(row.closed ? "termCloseTab" : "termEnd");
      close.setAttribute("aria-label", close.dataset.tooltip);
    }
  }

  function windowsChanged(rows) {
    nativeRows = rows;
    updateStatus();
  }

  function send(engine, data) {
    if (!data || rowFor(engine.id)?.closed !== false || engine.replay) return;
    engine.pending += data;
    if (engine.writing) return;
    engine.writing = true;
    async function flush() {
      try {
        while (engine.pending && engines.get(engine.id) === engine) {
          let length = Math.min(32768, engine.pending.length);
          const interrupt = engine.pending.indexOf("\x03");
          if (interrupt >= 0) length = Math.min(length, interrupt + 1);
          if (length < engine.pending.length && /[\ud800-\udbff]/.test(engine.pending[length - 1])) length--;
          const part = engine.pending.slice(0, length);
          engine.pending = engine.pending.slice(length);
          await call("input", {id: engine.id, data: part});
          // Windows PowerShell flushes its input buffer while handling Ctrl+C.
          if (part.endsWith("\x03")) await new Promise(resolve => setTimeout(resolve, 120));
        }
      } catch (error) {
        engine.pending = "";
        report(error);
      } finally {
        engine.writing = false;
      }
    }
    flush();
  }

  async function paste(engine, text, files) {
    if (engine.id !== active || !current()) return;
    if (files) {
      const result = await call("paste-files", {id:engine.id});
      text = result.paths.map(path => /\s/.test(path) ? '"' + path + '"' : path).join(" ");
    }
    if (!text || engine.id !== active || !current()) return;
    if (/[\r\n]/.test(text) && !window.confirm(t("termBigPaste"))) return;
    engine.term.paste(text);
  }

  function copy(engine, singleLine = false) {
    const {term, host} = engine;
    const transcript = host.querySelector(".term-readback.reading .term-turns");
    const selection = transcript ? window.getSelection() : null;
    if (transcript && (!selection?.rangeCount || !transcript.contains(selection.getRangeAt(0).commonAncestorContainer))) return false;
    const text = selection ? selection.toString() : term.getSelection();
    if (!text) return false;
    navigator.clipboard.writeText(singleLine ? text.replace(/\r?\n/g, "") : text).then(() => {
      if (selection) {
        if (selection.toString() === text) selection.removeAllRanges();
      } else if (term.getSelection() === text) term.clearSelection();
    }).catch(() => toast(t("termCopyFail"), true));
    return true;
  }

  function forwardConsoleKey(event,engine) {
    const {term} = engine;
    const streamMode = term.modes.bracketedPasteMode && ["claude","gemini"].includes(rowFor(engine.id)?.agent);
    const sequence = consoleKey(event,streamMode);
    if (!sequence) return true;
    event.preventDefault();
    term.input(sequence,true);
    return false;
  }

  function installKeys(engine) {
    const {term, host} = engine;
    term.attachCustomKeyEventHandler(event => {
      if (event.isComposing || event.type !== "keydown") return true;
      acknowledge(engine.id);
      const key = event.key.toLowerCase();
      if (event.shiftKey && !event.altKey && term.buffer.active.type === "normal") {
        if (key === "pageup" || key === "pagedown") {
          event.preventDefault();
          term.scrollPages(key === "pageup" ? -1 : 1);
          return false;
        }
        if (event.ctrlKey && (key === "home" || key === "end")) {
          event.preventDefault();
          if (key === "home") engine.history.top();
          else term.scrollToBottom();
          return false;
        }
      }
      if (event.ctrlKey && key === "c" && term.hasSelection()) {
        event.preventDefault();
        copy(engine);
        return false;
      }
      if (event.ctrlKey && key === "v" || event.shiftKey && key === "insert") return false;
      if (event.ctrlKey && event.shiftKey && key === "f") {
        event.preventDefault();
        openFind();
        return false;
      }
      if (event.ctrlKey && !event.altKey && ["+", "=", "-", "0"].includes(key)) {
        event.preventDefault();
        scale(key === "0" ? 100 : zoom + (key === "-" ? -10 : 10));
        return false;
      }
      if (event.ctrlKey && event.shiftKey && key === "d") {
        event.preventDefault();
        if (!event.repeat) {
          maximized = false;
          if (layout === "single") layout = panes.clientWidth >= panes.clientHeight ? "columns" : "rows";
          else if (visible.length >= 2) layout = "grid";
          duplicate(rowFor(engine.id)).catch(report);
        }
        return false;
      }
      if (event.altKey && !event.ctrlKey && !maximized && layout !== "single" && key.startsWith("arrow")) {
        const horizontal = key === "arrowleft" || key === "arrowright";
        const step = key === "arrowleft" || key === "arrowup" ? -1 : 1;
        const width = layout === "rows" ? 1 : 2;
        const at = visible.indexOf(engine.id);
        const next = at + (horizontal ? step : step * width);
        if (event.shiftKey && (horizontal ? layout !== "rows" : layout !== "columns")) {
          if (horizontal) splitX = clamp(splitX + step * 3, 18, 82);
          else splitY = clamp(splitY + step * 3, 18, 82);
          positions();
          remember();
        } else if (!event.shiftKey && visible[next] && (!horizontal || Math.floor(next/width) === Math.floor(at/width))) {
          choose(visible[next]);
        } else return forwardConsoleKey(event,engine);
        event.preventDefault();
        return false;
      }
      if (event.altKey && !event.ctrlKey && /^[1-4]$/.test(key)) {
        event.preventDefault();
        const id = displayed()[Number(key)-1];
        if (!id) return true;
        choose(id);
        return false;
      }
      if (key === "f11" && !event.altKey && !event.ctrlKey && !event.shiftKey) return false;
      return forwardConsoleKey(event,engine);
    });
    host.addEventListener("paste", event => {
      if (event.target.closest(".term-readback")) return;
      event.preventDefault();
      event.stopPropagation();
      paste(engine, event.clipboardData.getData("text/plain"), event.clipboardData.files.length > 0).catch(report);
    }, true);
    installConsoleRightClick(engine, singleLine => copy(engine, singleLine), () => {
      navigator.clipboard.readText().then(text => paste(engine, text, !text),
        () => toast(t("termPasteFail"), true)).catch(error => {
        if (error.code === "chat_clipboard") toast(t("termClipboardEmpty"));
        else report(error);
      });
    });
    host.addEventListener("wheel", event => {
      if (event.target.closest(".term-readback")) return;
      if (!event.deltaY) return;
      if (event.ctrlKey) {
        event.preventDefault();
        event.stopPropagation();
        scale(zoom + (event.deltaY < 0 ? 10 : -10));
      } else if (term.buffer.active.type === "normal" && term.buffer.active.baseY &&
                 (event.shiftKey || term.modes.mouseTrackingMode === "none")) {
        event.preventDefault();
        event.stopPropagation();
        const unit = event.deltaMode === 2 ? term.rows : event.deltaMode === 1 ? 1 : 1 / 32;
        engine.scrollDelta = (engine.scrollDelta || 0) + event.deltaY * unit;
        const lines = Math.trunc(engine.scrollDelta);
        engine.scrollDelta -= lines;
        if (lines < 0 && term.buffer.active.viewportY === 0) engine.history.overscroll();
        else if (lines) term.scrollLines(lines);
      }
    }, {passive:false, capture:true});
  }

  function makeEngine(row) {
    const host = document.createElement("div");
    host.className = "term-screen";
    // Paint behind the terminal so ANSI backgrounds, selections and the cursor stay intact.
    host.innerHTML = '<div class="term-watermark" aria-hidden="true"></div>';
    host.style.setProperty("--term-size", font()+"px");
    const linkHandler = terminalLinkHandler(host,row.id);
    const term = new Terminal({
      linkHandler, cols:row.cols, rows:row.rows, fontSize:font(), fontFamily:'"Cascadia Mono", "Cascadia Code", Consolas, "Microsoft YaHei UI", monospace',
      cursorBlink:true, cursorStyle:"bar", cursorWidth:2, cursorInactiveStyle:"outline",
      scrollback:10000, theme, lineHeight:1.12, allowProposedApi:true, allowTransparency:true,
      windowsPty:row.packagedConpty ? undefined : {backend:"conpty", buildNumber:state.windowsBuild},
      scrollOnUserInput:true,
      rightClickSelectsWord:false, macOptionIsMeta:false, minimumContrastRatio:1,
    });
    const engine = {id:row.id, host, term, cursor:0, pending:"", writing:false,
      fit:new FitAddon.FitAddon(), search:new SearchAddon.SearchAddon(), replay:!row.localStart};
    term.loadAddon(engine.fit);
    term.loadAddon(engine.search);
    term.loadAddon(new Unicode11Addon.Unicode11Addon());
    term.unicode.activeVersion = "11";
    term.registerLinkProvider({provideLinks(line, callback) {
      callback(terminalLineLinks(term,line,linkHandler));
    }});
    if (supportsReadback(row)) engine.readback = agentReadback(engine,call);
    if (row.agent === "codex") {
      engine.navigation = codexPromptNavigation(term, () =>
        current() && active === engine.id && engines.get(engine.id) === engine && !engine.replay &&
        !rowFor(engine.id)?.closed && !document.hidden && !document.querySelector("dialog[open]"),
        data => send(engine, data), engine.readback);
    }
    term.onData(data => {
      send(engine, data);
      engine.navigation?.input(data);
    });
    installKeys(engine);
    engines.set(row.id, engine);
    return engine;
  }

  let draggingDivider;
  function canFit(engine) {
    return current() && !document.hidden && !draggingDivider?.isConnected &&
      engines.get(engine.id) === engine && engine.host.offsetWidth && engine.host.offsetHeight;
  }

  async function redrawTerminal(engine) {
    const {term,id} = engine;
    if (engine.redrawing || rowFor(id)?.closed !== false) return;
    // A same-size ConPTY resize is a no-op. Keep the browser grid fixed and
    // let the application redraw without synthesizing input or restarting it.
    engine.redrawing = true;
    try {
      await call("resize", {id,cols:term.cols,rows:term.rows > 5 ? term.rows-1 : term.rows+1});
      // Codex can wait roughly 500 ms for a cursor report when a tab loses
      // visibility. Restoring too soon collapses both changes into a no-op.
      await new Promise(resolve => setTimeout(resolve, 750));
    } finally {
      engine.redrawing = false;
      // Use the latest dimensions even if the user switched tabs or resized the pane.
      if (engines.get(id) === engine && rowFor(id)?.closed === false) {
        await call("resize", {id,cols:term.cols,rows:term.rows});
      }
    }
  }

  function sizeEngine(engine) {
    clearTimeout(engine.timer);
    if (!canFit(engine)) return;
    if (engine.replay) {
      engine.needResize = true;
      return;
    }
    // Use one stable measurement for both grids, after reparenting, dragging
    // and initial history replay. Never forward a hidden pane's 2x1 layout.
    const force = engine.needResize || engine.forceFit;
    engine.forceFit = force;
    engine.needResize = false;
    engine.timer = setTimeout(() => {
      if (!canFit(engine)) return;
      if (engine.replay) { engine.needResize = true; return; }
      const proposed = engine.fit.proposeDimensions();
      if (!proposed || proposed.cols < 20 || proposed.rows < 5) return;
      const cols = Math.min(proposed.cols, 600), rows = Math.min(proposed.rows, 300);
      const same = engine.term.cols === cols && engine.term.rows === rows;
      const redraw = engine.requestRedraw ||
        (engine.replayGap && engine.term.buffer.active.type === "alternate") ||
        (engine.checkClippedFrame && rowFor(engine.id)?.agent === "codex" && incompleteCodexPrompt(engine.term));
      engine.requestRedraw = engine.replayGap = engine.checkClippedFrame = false;
      if (same && redraw) {
        engine.forceFit = false;
        redrawTerminal(engine).catch(() => { engine.needResize = true; toast(t("termResizeFailed"), true); });
        return;
      }
      if (same && !force) return;
      engine.forceFit = false;
      engine.term.resize(cols, rows);
      if (!rowFor(engine.id)?.closed) {
        call("resize", {id:engine.id, cols, rows}).catch(() => { engine.needResize = true; });
      }
    }, 125);
  }

  function fitVisible() {
    for (const id of displayed()) {
      const engine = engines.get(id);
      if (engine) sizeEngine(engine);
    }
  }

  function mount(row, box) {
    const engine = engines.get(row.id) || makeEngine(row);
    box.append(engine.host);
    if (!engine.observer) {
      engine.term.open(engine.host);
      engine.resetHistory = installConsoleHistory(engine.term, !row.packagedConpty && state.windowsBuild < 21376);
      try {
        const gpu = new WebglAddon.WebglAddon();
        gpu.onContextLoss(() => gpu.dispose());
        engine.term.loadAddon(gpu);
      } catch { /* Chromium can disable GPU acceleration in remote sessions. */ }
      engine.observer = new ResizeObserver(() => sizeEngine(engine));
      engine.observer.observe(engine.host);
    }
    if (!engine.history) {
      engine.history = pagedTerminalHistory(engine,call,() => engines.get(row.id) === engine);
      engine.ready = engine.history.restore().catch(() => {
        if (engines.get(row.id) === engine) {
          engine.cursor = 0;
          engine.term.reset();
          engine.resetHistory();
          engine.history.reset();
        }
      });
    }
    sizeEngine(engine);
    engine.term.refresh(0, engine.term.rows - 1);
  }

  function dispose(id) {
    const engine = engines.get(id);
    if (!engine) return;
    clearTimeout(engine.timer);
    engine.history?.reset();
    engine.navigation?.clear();
    engine.readback?.hide();
    engine.observer?.disconnect();
    engine.term.dispose();
    engines.delete(id);
  }

  function acknowledge(id) {
    const row = rowFor(id);
    if (!row || !hasWindowReply(row)) return;
    if (!row.transcriptReply) call("seen", {id, at:row.workAt}).catch(report);
    else replies.clear(id);
    row.unreadReply = false;
    if (row.workState === "done") row.workState = "";
    updateStatus();
  }

  function focus(id, read = true) {
    if (!rowFor(id)) return;
    active = id;
    remember();
    if (read) acknowledge(id);
    updateStatus();
    if (current() && !document.querySelector("dialog[open]")) {
      const engine = engines.get(active);
      const readback = engine?.host.querySelector(".term-readback.reading .term-turns");
      if (readback) readback.focus({preventScroll:true});
      else engine?.term.focus();
    }
  }

  function choose(id, slot = -1) {
    if (!rowFor(id)) return;
    reveal = id;
    if (displayed().includes(id)) return focus(id);
    const index = slot >= 0 ? slot : Math.max(0, visible.indexOf(active));
    if (visible.includes(id)) visible[visible.indexOf(id)] = visible[index];
    visible[index] = id;
    active = id;
    acknowledge(id);
    drawPanes(true);
  }

  function control(action, symbol, tip) {
    const label = escapeHtml(t(tip));
    return `<button type="button" data-term="${action}" aria-label="${label}" data-tooltip="${label}">${icon(symbol)}</button>`;
  }

  function positions() {
    panes.style.setProperty("--split-x", splitX + "%");
    panes.style.setProperty("--split-y", splitY + "%");
  }

  function drawPanes(autofocus = false) {
    if (!current() || !rendererReady) return;
    // The renderer can load before the host replies. Do not overwrite saved
    // pane positions with an empty layout during reconnection.
    if (!loaded && state.terminalHostActive && !sessions.length) return;
    if (!rowFor(active)) active = sessions[0]?.id || "";
    if (!active) maximized = false;
    visible = visible.filter(id => rowFor(id));
    const count = layoutSizes[layout];
    if (active && !visible.slice(0, count).includes(active)) {
      visible = [active, ...visible.filter(id => id !== active)];
    }
    for (const row of sessions) {
      if (visible.length >= count) break;
      if (!visible.includes(row.id)) visible.push(row.id);
    }
    visible = visible.slice(0, count);
    const view = maximized ? "single" : layout;
    panel.classList.toggle("rail-off", !rail);
    panes.dataset.layout = view;
    positions();
    $("#term-find").classList.add("hidden");
    for (const button of $$(".term-layouts button", panel)) {
      button.setAttribute("aria-pressed", String(button.dataset.term === view));
    }
    $("[data-term=rail]", panel).setAttribute("aria-pressed", String(rail));
    $("[data-term=reset]", panel).textContent = zoom + "%";
    dismissPaneCue(true);
    panes.replaceChildren();
    for (let i = 0; i < layoutSizes[view]; i++) {
      const row = rowFor(displayed()[i]);
      const box = document.createElement("section");
      box.className = "term-box";
      panes.append(box);
      if (!row) {
        box.classList.add("term-empty");
        if (view === "single") {
          box.innerHTML = `<div class="term-welcome"><button data-term="new">${icon("plus")}${t("termNew")}</button><small>${t("termHint")}</small></div>`;
        } else {
          box.innerHTML = `<button data-term="new" data-slot="${i}">${icon("plus")}${t("termNew")}</button>`;
        }
        continue;
      }
      box.dataset.id = row.id;
      box.innerHTML = `<div class="term-bar"><div class="term-target"></div><span class="term-state"></span>
        ${control("restart","refresh","termRestart")}${supportsReadback(row) ? control("transcript","clock","termTranscript") : ""}${control("rename","edit","termRename")}${control("duplicate","plus","term.duplicate")}
        ${layout !== "single" ? control("maximize","expand","term.maximize") : ""}
        ${control("end","close","termEnd")}</div>`;
      mount(row, box);
    }
    for (const axis of view === "grid" ? ["x","y"] : view === "columns" ? ["x"] : view === "rows" ? ["y"] : []) {
      const divider = document.createElement("div");
      divider.className = "term-divider " + axis;
      divider.dataset.axis = axis;
      divider.dataset.tooltip = t("term.drag");
      panes.append(divider);
    }
    updateStatus();
    remember();
    if (active && autofocus) focus(active, false);
    schedule(0);
  }

  function schedule(delay) {
    clearTimeout(scheduled);
    if (delay === 0) {
      controller?.abort();
      version = -1;
    }
    scheduled = setTimeout(poll, delay);
  }

  async function poll() {
    if (!state?.embeddedTerminals || workbenchStopped || (!current() && !sessions.length && !state.terminalHostActive)) {
      scheduled = undefined;
      return;
    }
    const signal = (controller = new AbortController()).signal;
    const cursors = {};
    if (current()) for (const id of displayed()) {
      const engine = engines.get(id);
      if (engine) {
        await engine.ready;
        if (signal.aborted) return;
        if (engines.get(id) === engine) cursors[id] = engine.cursor;
      }
    }
    let delay = 1500;
    try {
      const icons = new Map(sessions.filter(row => row.iconImage && row.iconKey).map(row => [row.iconKey, row.iconImage]));
      const replaying = Object.keys(cursors).some(id => engines.get(id)?.replay);
      const data = await call("poll", {cursors, version, knownIcons:[...icons.keys()], wait:version >= 0 && !replaying}, signal);
      if (signal.aborted) return;
      if (!connected) for (const engine of engines.values()) engine.needResize = true;
      connected = true;
      data.sessions = data.sessions.filter(row => row.exit !== 0);
      replies.sync(data.sessions);
      const changed = version !== data.version || data.sessions.some((row,i) =>
        row.workState !== sessions[i]?.workState || row.unreadReply !== sessions[i]?.unreadReply ||
        windowPhase(row) !== windowPhase(sessions[i] || {}));
      version = data.version;
      const structural = !loaded || sessions.map(row => row.id).join() !== data.sessions.map(row => row.id).join();
      const messagesChanged = data.sessions.some((row,i) => row.historyVersion !== sessions[i]?.historyVersion ||
        row.messageCount !== sessions[i]?.messageCount || row.recordId !== sessions[i]?.recordId);
      const updated = data.sessions.some((row,i) => row.cwd !== sessions[i]?.cwd ||
        row.agentCwd !== sessions[i]?.agentCwd || row.arguments !== sessions[i]?.arguments);
      loaded = true;
      sessions = data.sessions;
      for (const row of sessions) if (row.iconKey) row.iconImage ||= icons.get(row.iconKey);
      state.terminalHostActive = sessions.length > 0;
      for (const id of engines.keys()) if (!rowFor(id)) dispose(id);
      if (structural && current()) drawPanes(document.activeElement === document.body);
      else if (changed || structural) updateStatus();
      else if (updated) drawList();
      if (messagesChanged && !changed && !structural) wtHistory.sync();
      await Promise.all(data.blocks.map(block => {
        const engine = engines.get(block.id);
        if (!engine || engine.cursor !== cursors[block.id]) return;
        let prefix = "";
        if (block.reset) {
          engine.navigation?.clear();
          // Older running hosts lack a boundary marker. Keep the last known
          // modes on a gap instead of demoting a full-screen app to a shell.
          prefix = block.modePrefix ?? replayInputModes(engine.term);
          engine.term.reset();
          engine.resetHistory();
          engine.replay = true;
          engine.replayGap = true;
          engine.needResize = true;
          engine.history.reset(true);
        }
        engine.receiving = true;
        engine.cursor = block.cursor;
        return new Promise(resolve => engine.term.write(prefix + block.text, () => {
          engine.receiving = false;
          if (!block.more) {
            engine.replay = false;
            engine.history.schedule();
          }
          resolve();
        }));
      }));
      if (current()) for (const id of displayed()) {
        const engine = engines.get(id);
        if (!engine) continue;
        // A metadata-only poll can create an engine but cannot finish replay.
        // Old device queries must never send escape sequences into a live shell.
        if (Object.hasOwn(cursors,id) && !data.blocks.some(block => block.id === id)) engine.replay = false;
        const row = rowFor(id);
        if (row?.resizeError && engine.resizeError !== data.version && !row.closed) {
          engine.resizeError = data.version;
          if (engine.term.cols !== row.cols || engine.term.rows !== row.rows) {
            engine.term.resize(row.cols, row.rows);
            toast(t("termResizeFailed"), true);
          }
        }
        if (engine.needResize && !engine.replay) sizeEngine(engine);
      }
      delay = !sessions.length ? 5000 : data.mixedHosts && !data.blocks.length ? (current() ? 75 : 800) : 12;
    } catch (error) {
      if (signal.aborted) return;
      if (connected && current()) toast(t("termDisconnect"), true);
      connected = false;
    } finally {
      if (!signal.aborted) schedule(delay);
    }
  }

  function duplicate(row) {
    if (!directRecord(row.file)) return start({file:row.file});
    const [,entryKey,environmentId] = scriptWindowKey(row.file).split("/").at(-1).split("-");
    return start({entryKey,environmentId,cwd:directory(row)});
  }

  async function start(source, slot = -1) {
    if (starting) throw Object.assign(new Error(),{code:"terminal_busy"});
    starting = true;
    if (picker.open && !source.entryKey) picker.close();
    if (!current()) {
      history.pushState(null, "", TAB_HASHES.terminals);
      navigateToLocation();
    }
    try {
      await loadEngine();
      panel.setAttribute("aria-busy", "true");
      const size = panes.getBoundingClientRect();
      const across = !maximized && ["columns", "grid"].includes(layout) ? 2 : 1;
      const down = !maximized && ["rows", "grid"].includes(layout) ? 2 : 1;
      const cols = clamp(Math.floor((size.width / across - 28) / (font() * .6)), 20, 600);
      const rows = clamp(Math.floor((size.height / down - 52) / (font() * 1.3)), 5, 300);
      const row = await call("start", {...source, cols, rows});
      row.localStart = true;
      if (source.replace) {
        sessions = sessions.filter(item => item.id !== source.replace);
        visible = visible.map(item => item === source.replace ? row.id : item);
        slot = visible.indexOf(row.id);
        dispose(source.replace);
      }
      if (!rowFor(row.id)) sessions.push(row);
      if (!source.replace) visible = visible.filter(id => id !== row.id);
      reveal = row.id;
      phaseFilter=scopeValue="";populateScopes();summary();
      if (slot < 0 && !maximized && visible.length < layoutSizes[layout]) slot = visible.length;
      if (slot < 0 || slot > visible.length) slot = Math.max(0, visible.indexOf(active));
      visible[slot] = row.id;
      active = row.id;
      remember();
      if (current()) drawPanes(true);
      else schedule(0);
    } finally {
      starting = false;
      panel.removeAttribute("aria-busy");
    }
  }

  function scale(value) {
    zoom = clamp(value, 60, 200);
    for (const engine of engines.values()) {
      engine.term.options.fontSize = font();
      engine.host.style.setProperty("--term-size",font()+"px");
      sizeEngine(engine);
    }
    remember();
    $("[data-term=reset]", panel).textContent = zoom + "%";
    engines.get(active)?.term.focus();
  }

  function openFind() {
    if (!active) return;
    find.classList.remove("hidden");
    findInput.focus();
    findInput.select();
  }

  let searchTicket = 0;
  async function search(previous) {
    const engine = engines.get(active), value = findInput.value, ticket = ++searchTicket;
    if (!engine) return;
    const run = () => previous ? engine.search.findPrevious(value) : engine.search.findNext(value);
    if (run() || !value) return;
    await new Promise(r => setTimeout(r,180));
    while (ticket === searchTicket && engine.id === active && !find.classList.contains("hidden") &&
           await engine.history.older()) {
      if (ticket !== searchTicket || engine.id !== active || find.classList.contains("hidden") || run()) break;
    }
  }

  function end(row) {
    const close = async () => {
      await call("close", {id:row.id});
      sessions = sessions.filter(item => item.id !== row.id);
      dispose(row.id);
      drawPanes();
    };
    if (row.exit) {
      openAction(t("termCloseTab"), t("termDismissFailure"), close, true, "termCloseTab");
      removalPreview(row,catalog().links.get(scriptWindowKey(row.file)));
      return;
    }
    if (row.closed) return close();
    const task=sessionState(row);
    openAction(t("termEnd"), (["working","attention","unknown"].includes(task)?t("stopWarning",{phase:t("phase."+task)})+"\n":"")+t("termEndConfirm"), close, true, "termEnd");
    removalPreview(row,catalog().links.get(scriptWindowKey(row.file)));
  }

  function focusAfterConfirm() {
    $("#action-dialog").addEventListener("close", () => {
      if (current()) engines.get(active)?.term.focus();
    }, {once:true});
  }

  async function action(button) {
    const op = button.dataset.term;
    const id = button.dataset.id || button.closest(".term-box")?.dataset.id || active;
    const row = entryFor(id);
    if (Object.hasOwn(layoutSizes, op)) {
      layout = op;
      maximized = false;
      drawPanes(true);
      return;
    }
    switch (op) {
      case "select": choose(id); break;
      case "native":
        await request("agent-script", row && hasWindowReply(row)
          ? {operation:"view-window-reply", id, workAt:row.workAt}
          : {operation:"focus-window", id});
        break;
      case "pin":
        if(row) { const key=recordKey(row); if(pinned.has(key))pinned.delete(key); else pinned.add(key); drawList();remember(); }
        break;
      case "details": if (row) showDetails(row); break;
      case "export": if (row) await setupGuide.exportBat(recordKey(row)); break;
      case "menu": showMenu(button.closest(".term-record"), button.getBoundingClientRect()); break;
      case "directory":
        await request("agent-script", {operation:"open-window-directory", id:recordKey(row), directory:directory(row)});
        break;
      case "transcript": focus(id); await engines.get(id)?.readback?.latest(); break;
      case "redraw": {
        if (!rowFor(id) || row.closed) return;
        choose(id);
        const engine = engines.get(id);
        if (engine && !engine.redrawing) {
          engine.requestRedraw = true;
          sizeEngine(engine);
        }
        break;
      }
      case "arguments": editArgs(row); break;
      case "forget":
        if (!row.closed || rowFor(id)) return;
        confirmForget(row);
        break;
      case "close-wt":
        openAction(t("closeAgentWindow"), (["working","attention","unknown"].includes(sessionState(row))?t("stopWarning",{phase:t("phase."+sessionState(row))})+"\n":"")+t("closeAgentWindowConfirm",{name:label(row)}),
          () => request("agent-script",{operation:"close-window", id}), true, "closeAgentWindow");
        break;
      case "restore-wt":
      case "restart":
      case "restore": {
        if (!row?.closed) return;
        const restart = op === "restart", wt = op === "restore-wt";
        const title = restart ? "termRestart" : wt ? "termResumeWT" : "termResume";
        const preview = {file:row.file, cwd:row.cwd || "", arguments:row.arguments || ""};
        const env = catalog().links.get(scriptWindowKey(row.file));
        hideTooltip();
        openAction(t(title), restart ? t("termRestartConfirm") : "", async () => {
          const now = catalog().links.get(scriptWindowKey(row.file));
          if (now?.node.id !== env?.node.id || now?.id !== env?.id || now?.directory !== env?.directory) {
            throw Object.assign(new Error(), {code:"term_launch_changed"});
          }
          if (wt) {
            await request("agent-script", {operation:"restore-window", id, preview});
            revealExternal(row.file);
            toast(t("agentWindowRestoring"));
            return;
          }
          await start({id:recordKey(row), preview, ...(restart ? {replace:row.id} : {})});
          focusAfterConfirm();
        }, false, title);
        launchSummary(row.file,env,row);
        break;
      }
      case "new": pick(Number(button.dataset.slot ?? -1)); break;
      case "duplicate": await duplicate(row); break;
      case "rail": rail = !rail; drawPanes(); break;
      case "larger": scale(zoom+10); break;
      case "smaller": scale(zoom-10); break;
      case "reset": scale(100); break;
      case "expand":
        document.body.classList.toggle("term-focus");
        engines.get(active)?.term.focus();
        break;
      case "maximize":
        active = id;
        maximized = !maximized;
        drawPanes(true);
        break;
      case "end": await end(row); break;
      case "rename": editIdentity(row); break;
      case "find": openFind(); break;
      case "prev": search(true); break;
      case "next": search(false); break;
      case "dismiss":
        find.classList.add("hidden");
        engines.get(active)?.term.clearSelection();
        engines.get(active)?.term.focus();
        break;
    }
  }

  function editArgs(row) {
    argsDialog.dataset.id = recordKey(row);
    $("#term-args-target").textContent = [label(row),directory(row)].filter(Boolean).join(" · ");
    argsValue.value = row.arguments || WINDOW_ARGUMENT_TEMPLATES[row.agent] || "";
    argsValue.setAttribute("aria-label",t("editAgentWindowArguments"));
    $(".form-error",argsDialog).textContent = "";
    argsDialog.showModal();
    const index = argsValue.value.indexOf("UUID");
    if (index !== -1) argsValue.setSelectionRange(index,index+4);
    else argsValue.select();
  }

  $("form",argsDialog).onsubmit = async event => {
    event.preventDefault();
    const error = $(".form-error",argsDialog);
    const submit = $(".primary",argsDialog);
    if (submit.disabled) return;
    if (/^(?:resume|--resume)\s+UUID(?:\s|$)/.test(argsValue.value.trimStart())) {
      error.textContent = t("agentWindowReplaceUUID");
      argsValue.focus();
      const i = argsValue.value.indexOf("UUID");
      argsValue.setSelectionRange(i,i+4);
      return;
    }
    submit.disabled = true;
    try {
      await request("agent-script", {operation:"save-window-arguments", id:argsDialog.dataset.id, arguments:argsValue.value});
      argsDialog.close();
      schedule(0);
    } catch (e) { error.textContent = errorText(e); }
    finally { submit.disabled = false; }
  };

  function revealExternal(file) {
    const env = catalog().links.get(scriptWindowKey(file));
    showRunning.checked = true;
    phaseFilter=scopeValue="";populateScopes();summary();
    if (env ? !match(envText(env) + " " + file,filter.value) : directRecord(file)) filter.value = "";
    filter.oninput();
  }

  function hideMenu() {
    menu.classList.add("hidden");
  }

  function showMenu(element, point) {
    const row = entryFor(element?.dataset.record);
    if (!row) return;
    hideTooltip();
    const embedded = !!rowFor(row.id);
    const option = (op, glyph, text, danger = false) =>
      `<button type="button" role="menuitem" data-id="${row.id}" data-term="${op}" class="${danger ? "destructive" : ""}">${icon(glyph)}${t(text)}</button>`;
    const actions = [];
    if (embedded && row.exit) actions.push(option("restart","refresh","termRestart"));
    if (embedded && !row.closed) actions.push(option("redraw","refresh","termRedraw"));
    if (!embedded && row.closed) actions.push(option("restore-wt","terminal","termResumeWT"));
    actions.push(option("pin","pin",pinned.has(recordKey(row))?"unpinRecord":"pinRecord"));
    actions.push(option("details","info","termDetails"));
    actions.push(option("rename","edit","termRename"));
    if (directory(row)) actions.push(option("directory","folder","openWindowDirectory"));
    if (row.canEditArguments) actions.push(option("arguments","terminal","editAgentWindowArguments"));
    actions.push(option("duplicate","plus","term.duplicate"));
    if (state.onboarding) actions.push(option("export","file","exportBat"));
    if (embedded) actions.push(option("end","powerOff",row.closed ? "termCloseTab" : "termEnd",true));
    else if (row.closed) actions.push(option("forget","trash","forgetAgentWindow",true));
    else actions.push(option("close-wt","powerOff","closeAgentWindow",true));
    menu.innerHTML = actions.join("");
    openMenu(element.firstElementChild, point);
  }

  function openMenu(anchor, point) {
    hideTooltip();
    menuAnchor = anchor;
    menu.classList.remove("hidden");
    menu.style.left = clamp(point.right ?? point.clientX, 6, innerWidth-menu.offsetWidth-8) + "px";
    menu.style.top = clamp(point.top ?? point.clientY, 6, innerHeight-menu.offsetHeight-8) + "px";
    $("button",menu).focus({preventScroll:true});
  }

  menu.onclick = event => {
    const button = event.target.closest("button");
    if (!button) return;
    hideMenu();
    if (button.dataset.file || entryFor(button.dataset.id)) action(button).catch(report);
  };
  document.addEventListener("pointerdown", event => {
    if (!menu.contains(event.target)) hideMenu();
  },true);
  list.addEventListener("scroll",hideMenu);
  window.addEventListener("resize",hideMenu);
  menu.onkeydown = event => {
    const options = $$("button",menu);
    const index = options.indexOf(document.activeElement);
    if (event.key === "Escape" || event.key === "Tab") {
      hideMenu();
      menuAnchor?.focus();
    } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      options[(index+(event.key === "ArrowDown" ? 1 : -1)+options.length)%options.length].focus();
    } else return;
    event.preventDefault();
    event.stopPropagation();
  };
  list.addEventListener("contextmenu", event => {
    const item = event.target.closest(".term-record");
    if (!item) return;
    event.preventDefault();
    showMenu(item,event);
  });

  function moveRecord(group, key, target) {
    const keys = groupRows[group].slice(), from = keys.indexOf(key), to = keys.indexOf(target);
    if (from < 0 || to < 0 || from === to) return;
    const all = [...new Set([...(order[group] || []), ...keys])];
    keys.splice(from,1);
    keys.splice(to,0,key);
    let index = 0;
    order[group] = all.map(id => keys.includes(id) ? keys[index++] : id);
    remember();
    drawList();
    $$("[data-key]",list).find(item => item.dataset.key === key && item.dataset.group === group)?.firstElementChild.focus();
  }
  list.onkeydown = event => {
    const item = event.target.closest("[data-key]");
    if (!item) return;
    if (event.key === "F10" && event.shiftKey) {
      event.preventDefault();
      showMenu(item, item.getBoundingClientRect());
    }
    if (event.altKey && ["ArrowUp","ArrowDown"].includes(event.key)) {
      event.preventDefault();
      event.stopPropagation();
      const {group,key} = item.dataset, keys = groupRows[group];
      moveRecord(group,key,keys[keys.indexOf(key)+(event.key === "ArrowUp" ? -1 : 1)]);
    }
  };
  function clearDrag() {
    draggingRow = null;
    $$("[data-key]",list).forEach(item => item.classList.remove("drag-source","drag-before","drag-after"));
  }
  list.ondragstart = event => {
    const item = event.target.closest("[data-key]");
    if (!item) return;
    hideTooltip();
    draggingRow = item;
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("application/x-terminal-record",item.dataset.key);
    item.classList.add("drag-source");
    hideMenu();
  };
  list.ondragover = event => {
    const item = event.target.closest("[data-key]");
    $$(".drag-before,.drag-after",list).forEach(el => el.classList.remove("drag-before","drag-after"));
    if (!draggingRow || item === draggingRow || item?.dataset.group !== draggingRow.dataset.group) return;
    event.preventDefault();
    item.classList.add(draggingRow.compareDocumentPosition(item) & 4 ? "drag-after" : "drag-before");
  };
  list.ondrop = event => {
    const item = event.target.closest("[data-key]");
    if (!draggingRow || item?.dataset.group !== draggingRow.dataset.group) return;
    event.preventDefault();
    const {group,key} = draggingRow.dataset;
    clearDrag();
    moveRecord(group,key,item.dataset.key);
  };
  list.ondragend = () => { clearDrag(); drawList(); };

  function setRailWidth(value = railWidth) {
    const max = Math.max(192, Math.min(640, Math.floor(panes.parentElement.clientWidth * .55)));
    const min = Math.min(224,max);
    const width = clamp(Math.round(value || innerWidth * .26), min, value ? max : Math.min(max,384));
    panel.style.setProperty("--rail-width", width + "px");
    railGrip.setAttribute("aria-valuemin",min);
    railGrip.setAttribute("aria-valuemax",max);
    railGrip.setAttribute("aria-valuenow",width);
    return width;
  }
  railGrip.onpointerdown = event => {
    if (event.button !== 0) return;
    const left = panes.parentElement.getBoundingClientRect().left;
    draggingDivider = railGrip;
    railGrip.setPointerCapture(event.pointerId);
    railGrip.onpointermove = e => { railWidth = setRailWidth(e.clientX-left); };
    railGrip.onlostpointercapture = () => {
      draggingDivider = railGrip.onpointermove = null;
      remember();
      fitVisible();
    };
  };
  function adjustRail(step) {
    railWidth = step ? setRailWidth(Number(railGrip.getAttribute("aria-valuenow")) + step) : 0;
    setRailWidth();
    remember();
    fitVisible();
  }
  railGrip.ondblclick = () => adjustRail(0);
  railGrip.onkeydown = event => {
    if (!["ArrowLeft","ArrowRight","Enter","Home"].includes(event.key)) return;
    event.preventDefault();
    event.stopPropagation();
    adjustRail(event.key === "ArrowRight" ? 16 : event.key === "ArrowLeft" ? -16 : 0);
  };
  window.addEventListener("resize", () => { if (current()) setRailWidth(); });

  function route() {
    const first = storageKey !== "terminal-desk:" + state.configPath;
    if (first) restore();
    const show = current();
    summary();
    if(show)populateScopes();
    document.body.classList.toggle("term-open", show);
    panel.classList.toggle("hidden", !show);
    if (!show) { dismissPaneCue(true); hideMenu(); document.body.classList.remove("term-focus"); }
    if (!state.embeddedTerminals) {
      if (show) panes.textContent = t("error.terminal_unavailable");
      return;
    }
    if ((show || sessions.length || state.terminalHostActive) && (first || !connected || !scheduled)) schedule(0);
    if (!show) return;
    for (const button of $$(".term-toolbar button:not([data-i18n]), #term-find button", panel)) {
      button.dataset.tooltip = t("term." + button.dataset.term);
      button.setAttribute("aria-label", button.dataset.tooltip);
    }
    setRailWidth();
    railGrip.dataset.tooltip = t("termRailWidth");
    railGrip.setAttribute("aria-label",t("termRailWidth"));
    $(".term-filters",panel).setAttribute("aria-label",t("termScope"));
    $(".term-cue-option",effects).dataset.tooltip = t("termSwitchCueHint");
    for (const control of $$("[data-hint]", effects)) {
      control.dataset.tooltip = t(control.dataset.hint);
      if (control.tagName === "BUTTON") control.setAttribute("aria-label", control.dataset.tooltip);
    }
    filter.setAttribute("aria-label", t("termFilter"));
    findInput.setAttribute("aria-label", t("termFindText"));
    loadEngine().then(() => drawPanes(document.activeElement !== filter)).catch(report);
  }

  panel.addEventListener("click", event => {
    const button = event.target.closest("button[data-term]");
    if (button) action(button).catch(report);
  });
  tabs.addEventListener("wheel", event => {
    if (tabs.scrollWidth <= tabs.clientWidth || !event.deltaY) return;
    event.preventDefault();
    tabs.scrollLeft += event.deltaY;
  }, {passive:false});
  showRunning.onchange = showClosed.onchange = filter.oninput = () => {
    drawList();
    remember();
  };
  switchCue.onchange = () => {
    if (!switchCue.checked) dismissPaneCue(true);
    remember();
  };
  filter.onkeydown = event => {
    if (event.key === "Enter" && !event.isComposing) $(".term-record > button", list)?.click();
  };
  function editIdentity(row) {
    if (!avatarEditor) {
      const fields = $(".script-window-emoji-editor", $("#terminal-avatar-template").content).cloneNode(true);
      $(".form-error", rename).before(fields);
      $$("[data-i18n]", fields).forEach(control => setLabel(control,t(control.dataset.i18n)));
      avatarEditor = scriptWindows.createAvatarEditor($("form",rename), rename, {
        isEditing:() => rename.open,
        onPreview:draft => {
          $("#term-avatar-preview").innerHTML = draft.emoji || draft.iconImage
            ? identity(draft) : titleLogo({agent:rename.dataset.agent});
        },
      });
    }
    rename.dataset.id = row.id || "";
    rename.dataset.agent = row.agent || "";
    $("#term-alias").value = row.alias || "";
    $("#term-alias").placeholder = row.title || t("termAliasHint");
    avatarEditor.reset(row);
    rename.showModal();
    $("#term-alias").select();
  }

  rename.addEventListener("close", () => {
    avatarEditor?.cancel();
    if (current() && !document.querySelector("dialog[open]")) engines.get(active)?.term.focus();
  });
  window.addEventListener("resize", () => { if (rename.open) avatarEditor.resize(); });
  document.addEventListener("visibilitychange", fitVisible);
  $("form", rename).onsubmit = async event => {
    event.preventDefault();
    const id = rename.dataset.id;
    const submit = $(".primary", rename);
    if (submit.disabled || avatarEditor.pending) return;
    submit.disabled = true;
    try {
      const changes = {id, alias:$("#term-alias").value, ...avatarEditor.changes()};
      if (!id) {
        if (picker.open) {
          newAlias.value = changes.alias;
          draftAvatar = {...draftAvatar, ...avatarEditor.changes()};
          previewIdentity();
        }
        rename.close();
        return;
      }
      const row = rowFor(id) ? await call("rename", changes)
        : await request("agent-script", {operation:"rename-window", ...changes});
      const previous = rowFor(id);
      if (previous) {
        Object.assign(previous, {alias:row.alias, emoji:row.emoji, iconImage:row.iconImage, iconKey:row.iconKey});
        updateStatus();
      }
      if (rename.dataset.id === id) rename.close();
      schedule(0);
    } catch (error) {
      $(".form-error", rename).textContent = errorText(error);
    } finally { submit.disabled = false; }
  };
  findInput.oninput = () => search(false);
  findInput.onkeydown = event => {
    if (event.key === "Escape") $("[data-term=dismiss]", find).click();
    if (event.key === "Enter") search(event.shiftKey);
  };
  panes.addEventListener("pointerdown", event => {
    const divider = event.target.closest(".term-divider");
    if (divider) {
      const rect = panes.getBoundingClientRect();
      divider.setPointerCapture(event.pointerId);
      draggingDivider = divider;
      divider.onpointermove = e => {
        if (divider.dataset.axis === "x") splitX = clamp(100 * (e.clientX-rect.left)/rect.width, 18, 82);
        else splitY = clamp(100 * (e.clientY-rect.top)/rect.height, 18, 82);
        positions();
      };
      divider.onlostpointercapture = () => {
        draggingDivider = null;
        divider.onpointermove = null;
        remember();
        fitVisible();
      };
      return;
    }
    const box = event.target.closest(".term-box[data-id]");
    if (box && !event.target.closest("button, a")) focus(box.dataset.id);
  });
  panes.addEventListener("dblclick", event => {
    if (event.target.closest(".term-divider")) {
      splitX = splitY = 50;
      positions();
      remember();
    }
    const bar = event.target.closest(".term-bar");
    if (bar && !event.target.closest("button")) $("[data-term=maximize]", bar)?.click();
  });
  document.addEventListener("keydown", event => {
    if (!current() || $("dialog[open]") || event.isComposing) return;
    if (event.key === "F11" && !event.altKey && !event.ctrlKey && !event.shiftKey) {
      event.preventDefault();
      $("[data-term=expand]", panel).click();
    } else if (event.key === "Escape" && document.body.classList.contains("term-focus") &&
               !event.target.closest(".xterm")) document.body.classList.remove("term-focus");
  });
  function historyRows() {
    return sessions.map(row => ({...row, id:recordKey(row), runtime:row.id}));
  }
  function visit(id) {
    if (!rowFor(id)) return;
    $('[data-tab="terminals"]').click();
    choose(id);
  }
  return {route, start, windowsChanged, confirmForget, historyRows, acknowledge, visit, related, fromResource, reopen, summary};
})();
