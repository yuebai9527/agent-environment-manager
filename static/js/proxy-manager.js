"use strict";

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));
const escapeHtml = value => String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const AUTHOR = "yuebai9527";
const AUTHOR_EMAIL = "yuebai9527@gmail.com";
const PROJECT_URL = `https://github.com/${AUTHOR}/agent-environment-manager`;
let state = null;
let messages = {};
let language = localStorage.getItem("proxy-manager-language") || "zh";
const TAB_HASHES = {nodes: "#nodes", agentEnvironments: "#agent-environments", wtHistory: "#message-history", backups: "#backups"};
const tabFromLocation = () => Object.keys(TAB_HASHES).find(key => TAB_HASHES[key] === location.hash) || "nodes";
let tab = tabFromLocation();
let token = "";
let workbenchStopped = false;
let nodeDisplay;
let nodeMigration = "";
let savingNodeOrder = false;
let syncingNodeDisplay = false;
let workbenchTimer, checkingWorkbench = false;
let workbenchFailures = 0, sessionNeedsRefresh = false;

function workbenchConnection(key) {
  const notice = $("#workbench-connection");
  notice.textContent = key ? t(key) : "";
  notice.dataset.status = key || "";
  notice.classList.toggle("hidden", !key);
}

async function renewWorkbenchSession(signal) {
  const session = await request("session", undefined, signal);
  if (token && token !== session.token) sessionNeedsRefresh = true;
  token = session.token;
  $("#stop-workbench").classList.toggle("hidden", !session.managed);
  const version = $("#project-version");
  if (session.version && version.textContent !== session.version) {
    version.textContent = session.version;
    version.href = `${PROJECT_URL}/releases/tag/${encodeURIComponent(session.version)}`;
  }
}

async function watchWorkbench() {
  if (checkingWorkbench) return;
  checkingWorkbench = true;
  clearTimeout(workbenchTimer);
  const previous = token;
  let reached = false;
  const slow = setTimeout(() => {
    if (!workbenchStopped && !workbenchFailures) workbenchConnection("workbenchSlow");
  }, 2500);
  try {
    await renewWorkbenchSession(AbortSignal.timeout(6000));
    reached = true;
    workbenchFailures = 0;
    if (workbenchStopped && previous === token && !sessionNeedsRefresh) return;
    workbenchStopped = false;
    // A late heartbeat alone does not invalidate the page or require a system scan.
    if (!state || sessionNeedsRefresh) {
      if (!Object.keys(messages).length) await localize();
      nodeDisplay = undefined;
      await refresh({includeBrowser: false, signal: AbortSignal.timeout(15000)});
      sessionNeedsRefresh = false;
      refreshTerminalPolicy().catch(() => {});
    }
    if (!workbenchStopped) {
      scriptWindows.connect();
      workbenchConnection();
    }
  } catch {
    if (workbenchStopped) workbenchConnection("workbenchStopped");
    else if (reached) workbenchConnection("workbenchStateRetry");
    else workbenchConnection(++workbenchFailures === 1 ? "workbenchRetry" : "workbenchReconnecting");
  } finally {
    clearTimeout(slow);
    if (reached && !workbenchStopped && !sessionNeedsRefresh && state?.nodeDisplay && !document.hidden && !savingNodeOrder &&
        !$(".node-group.is-dragging, #node-order-actions:popover-open")) {
      syncNodeDisplay().catch(() => {});
    }
    checkingWorkbench = false;
    workbenchTimer = setTimeout(watchWorkbench, document.hidden ? 30000 : workbenchFailures === 1 ? 1000 : 5000);
  }
}
let busyCount = 0;
let toastTimer;
let actionHandler = null;
let browserStatus = null;
let environmentPreview = 0;
let nodeAgentPreview = 0;
let environmentPathPreview = 0;
let upstreamDetection = 0;
let activeUpstreamTest = "";
let draftUpstreamTest = null;
let terminalPolicy = null;
const activeNodeTests = new Set();
const TEST_AGE_FORMATS = {
  zh: new Intl.RelativeTimeFormat("zh-CN", {style: "short"}),
  en: new Intl.RelativeTimeFormat("en", {style: "short"}),
};
const NODE_TEST_STATUSES = ["passed", "failed", "incomplete", "stale", "untested"];
const nodeFilters = {region: "", status: ""};
let retestBatch = null;
const ICONS = {
  external: '<path d="M7 17 18 6M7 6h11v11"/>',
  mail: '<rect x="2" y="5" width="20" height="14" rx="2"/><path d="m3 7 9 6 9-6"/>',
  image: '<rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="9" cy="9" r="1.5"/><path d="m3 17 5-4 4 3 5-6 4 5"/>',
  activity: '<path d="M21 12a9 9 0 1 1-9-9M16 4l2 1m2 3 1 2" />',
  alert: '<circle cx="12" cy="12" r="9"/><path d="M12 7v6m0 3h.01"/>',
  send: '<path d="M21 3 3 10l8 3 3 8 7-18ZM11 13 21 3"/>',
  rows: '<path d="M4 5h16M4 12h16M4 19h16"/>',
  paperclip: '<path d="m21 11-9 9a6 6 0 0 1-8-9l9-9a4 4 0 0 1 6 6l-9 9a2 2 0 1 1-3-3l8-8"/>',
  chat: '<path d="M5 4h14a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H9l-5 3v-3a2 2 0 0 1-1-2V6a2 2 0 0 1 2-2ZM7 9h10M7 13h6"/>',
  star: '<path d="m12 3 2.9 5.9 6.5.9-4.7 4.6 1.1 6.4-5.8-3-5.8 3 1.1-6.4-4.7-4.6 6.5-.9z"/>',
  quote: '<path d="m10 5-7 7 7 7v-4c7 0 9 1 11 5 0-8-3-11-11-11z"/>',
  forward: '<path d="m14 5 7 7-7 7v-4c-7 0-9 1-11 5 0-8 3-11 11-11z"/>',
  left: '<path d="m15 5-7 7 7 7"/>',
  right: '<path d="m9 5 7 7-7 7"/>',
  minus: '<path d="M5 12h14"/>',
  network: '<rect x="8" y="3" width="8" height="6" rx="1"/><path d="M12 9v4M5 17v-4h14v4"/><rect x="2" y="17" width="6" height="4" rx="1"/><rect x="16" y="17" width="6" height="4" rx="1"/>',
  archive: '<rect x="3" y="4" width="18" height="5" rx="1"/><path d="M5 9v11h14V9m-9 4h4"/>',
  help: '<circle cx="12" cy="12" r="9"/><path d="M9.5 9a2.5 2.5 0 0 1 5 0c0 2-2.5 2-2.5 4m0 3h.01"/>',
  folder: '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1z"/>',
  shield: '<path d="M12 3l8 3v6c0 4-3 7-8 9-5-2-8-5-8-9V6z"/><path d="m9 12 2 2 4-4"/>',
  refresh: '<path d="M20 7v5h-5m-11 5v-5h5"/><path d="M5 10a7 7 0 0 1 12-4l3 4M4 14l3 4a7 7 0 0 0 12-4"/>',
  power: '<path d="M12 3v9m5-6a8 8 0 1 1-10 0"/>',
  powerOff: '<path d="M12 3v6m5-3a8 8 0 0 1 2.6 10m-2.1 2.8A8 8 0 0 1 7 6M3 3l18 18"/>',
  chart: '<path d="M2 12h4l3-6 4 12 3-6h6"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  terminal: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m7 9 3 3-3 3m6 0h4"/>',
  minimize: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M8 14h8"/>',
  plug: '<path d="M8 3v5m8-5v5M6 8h12v4a6 6 0 0 1-12 0zm6 10v3"/>',
  globe: '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c4 4 4 14 0 18m0-18c-4 4-4 14 0 18"/>',
  block: '<circle cx="12" cy="12" r="9"/><path d="m6 6 12 12"/>',
  restore: '<path d="M7 5H3v4m0 0a9 9 0 1 1 0 6m0-6 4-4m5 3v5h4"/>',
  file: '<path d="M6 3h8l4 4v14H6zm8 0v5h4m-9 5h6m-6 4h6"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  search: '<circle cx="10.5" cy="10.5" r="5.5"/><path d="m15 15 5 5"/>',
  copy: '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2"/>',
  edit: '<path d="m15 5 4 4M5 19l1-5L17 3l4 4-11 11z"/>',
  note: '<path d="M5 3h14v12l-6 6H5zm8 18v-6h6M8 8h8m-8 4h5"/>',
  trash: '<path d="M4 6h16M9 6V3h6v3M6 6l1 15h10l1-15m-8 4v7m4-7v7"/>',
  check: '<path d="m5 12 4 4L19 6"/>',
  close: '<path d="m6 6 12 12M18 6 6 18"/>',
  grip: '<path d="M8 5h.01m7.99 0h.01M8 12h.01m7.99 0h.01M8 19h.01m7.99 0h.01" stroke-width="3.5"/>',
  pin: '<path d="M16 3 21 8 18 9 15 12 15 16 13 18 6 11 8 9h4l3-3 1-3ZM10 15l-7 6"/>',
  up: '<path d="M12 19V5m-6 6 6-6 6 6"/>',
  down: '<path d="M12 5v14m-6-6 6 6 6-6"/>',
  parse: '<path d="M5 4h14v16H5zM8 8h8m-8 4h5m-5 4h8"/>',
};
const ACTION_ICONS = {
  "copy-node": "copy", "node-note": "note", "add-http": "plus", "add-port-pair": "plus", "node-edit": "edit",
  "node-delete": "trash", "node-test": "chart", "entry-agent": "plus",
  "copy-socks": "copy", "copy-http": "copy", "edit-socks": "edit", "edit-http": "edit", restore: "restore",
  "script-edit": "edit", "script-folder": "folder", "script-delete": "trash",
  "env-generate": "terminal", "env-scripts": "file", "env-open": "folder",
  "env-edit": "edit", "env-note": "note", "env-remove": "trash",
};
const AGENT_NAMES = {claude: "Claude Code", codex: "Codex", gemini: "Gemini CLI",
  antigravity: "Antigravity CLI", "antigravity-acp": "Antigravity ACP"};
const WINDOW_ARGUMENT_TEMPLATES = {
  codex: "resume UUID --dangerously-bypass-approvals-and-sandbox --dangerously-bypass-hook-trust",
  claude: "--resume UUID --dangerously-skip-permissions",
  antigravity: "--resume UUID --dangerously-skip-permissions",
};
const AGENT_PROVIDERS = {claude: "Anthropic", codex: "OpenAI", gemini: "Google",
  antigravity: "Google", "antigravity-acp": "Google"};
const AGENT_LOGOS = {claude: "claude-code", codex: "codex", gemini: "gemini",
  antigravity: "antigravity", "antigravity-acp": "antigravity"};
const FLAG_CODES = `
  AD AE AF AG AI AL AM AO AQ AR AS AT AU AW AX AZ BA BB BD BE BF BG BH BI BJ BL BM BN BO BQ BR BS BT BV BW BY BZ
  CA CC CD CF CG CH CI CK CL CM CN CO CR CU CV CW CX CY CZ DE DJ DK DM DO DZ EC EE EG EH ER ES ET FI FJ FK FM FO FR
  GA GB GD GE GF GG GH GI GL GM GN GP GQ GR GS GT GU GW GY HK HM HN HR HT HU ID IE IL IM IN IO IQ IR IS IT JE JM JO JP
  KE KG KH KI KM KN KP KR KW KY KZ LA LB LC LI LK LR LS LT LU LV LY MA MC MD ME MF MG MH MK ML MM MN MO MP MQ MR MS MT MU MV MW MX MY MZ
  NA NC NE NF NG NI NL NO NP NR NU NZ OM PA PE PF PG PH PK PL PM PN PR PS PT PW PY QA RE RO RS RU RW SA SB SC SD SE SG SH SI SJ SK SL SM SN SO SR SS ST SV SX SY SZ
  TC TD TF TG TH TJ TK TL TM TN TO TR TT TV TW TZ UA UG UM US UY UZ VA VC VE VG VI VN VU WF WS XK YE YT ZA ZM ZW
`.trim().split(/\s+/);

const FLAG_REGION_NAMES = (() => {
  const names = new Map([
    ["中国香港", "HK"], ["中国澳门", "MO"], ["south korea", "KR"], ["republic of korea", "KR"],
    ["north korea", "KP"], ["russian federation", "RU"], ["united states of america", "US"],
  ]);
  for (const locale of ["zh-CN", "zh-TW", "en"]) {
    const regions = new Intl.DisplayNames([locale], {type: "region", fallback: "none"});
    for (const code of FLAG_CODES) {
      const name = regions.of(code)?.normalize("NFKC").toLowerCase();
      if (name && !names.has(name)) names.set(name, code);
    }
  }
  return [...names].sort(([a], [b]) => b.length - a.length);
})();

function icon(name) {
  return ICONS[name] ? `<svg class="icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round">${ICONS[name]}</svg>` : "";
}

function applicationIcon(data) {
  return typeof data === "string" && data.length <= 32768 && /^[A-Za-z0-9+/]+={0,2}$/.test(data)
    ? `<img class="application-icon" alt="" src="data:image/png;base64,${data}">` : "";
}

function setLabel(element, label, image) {
  const graphic = applicationIcon(image) || icon(element.dataset.icon);
  element.innerHTML = graphic ? `${graphic}<span>${escapeHtml(label)}</span>` : escapeHtml(label);
}

function supportsOptionGraphics(select) {
  return !!select.querySelector("selectedcontent") && CSS.supports("appearance: base-select") &&
    CSS.supports("selector(select::picker(select))");
}

function setOptionGraphic(option, graphic, directory = "") {
  const label = document.createElement("span");
  label.className = "select-option-text";
  label.textContent = option.text;
  if (directory) {
    const path = document.createElement("code");
    path.className = "environment-option-path";
    path.textContent = directory;
    label.append(" ", path);
  }
  option.innerHTML = graphic;
  option.append(label);
}

function tooltipAttributes(label, focusable = false) {
  return label ? ` data-tooltip="${escapeHtml(label)}"${focusable ? ' tabindex="0"' : ""}` : "";
}

function initTooltips() {
  const tooltip = $("#tooltip");
  let target = null;
  function hide() {
    target?.removeAttribute("aria-describedby");
    target = null;
    tooltip.hidden = true;
  }
  function position() {
    const anchor = target.getBoundingClientRect();
    const width = tooltip.offsetWidth;
    const height = tooltip.offsetHeight;
    const above = anchor.top - height - 6;
    const left = anchor.left + (anchor.width - width) / 2;
    tooltip.style.left = `${Math.max(8, Math.min(left, document.documentElement.clientWidth - width - 8))}px`;
    tooltip.style.top = `${Math.max(8, above >= 8 ? above : Math.min(anchor.bottom + 6, window.innerHeight - height - 8))}px`;
  }
  function show(element) {
    if (!element || element === target || !element.dataset.tooltip) return;
    hide();
    if (element.hasAttribute("data-terminal-script")) return;
    target = element;
    const layer = target.closest("dialog") || document.body;
    const layers = $$(":scope > .script-windows-popup, :scope > #wt-history", layer).map(panel => Number(getComputedStyle(panel).zIndex) || 0);
    tooltip.style.zIndex = String(Math.max(30, ...layers) + 1);
    layer.append(tooltip);
    tooltip.textContent = target.dataset.tooltip;
    tooltip.hidden = false;
    if (target.getAttribute("aria-label") !== tooltip.textContent && target.textContent.trim() !== tooltip.textContent) {
      target.setAttribute("aria-describedby", tooltip.id);
    }
    position();
  }
  const hasKeyboardFocus = () => target === document.activeElement && target.matches(":focus-visible");
  document.addEventListener("pointerover", event => {
    if (event.pointerType !== "touch") show(event.target.closest("[data-tooltip]"));
  });
  document.addEventListener("pointerout", event => {
    if (target?.contains(event.target) && !target.contains(event.relatedTarget) && !hasKeyboardFocus()) hide();
  });
  document.addEventListener("focusin", event => {
    if (event.target.matches(":focus-visible")) show(event.target.closest("[data-tooltip]"));
  });
  document.addEventListener("focusout", hide);
  document.addEventListener("pointerdown", hide);
  document.addEventListener("keydown", event => {
    if (event.key === "Escape") hide();
  });
  function viewportChanged() {
    if (!target) return;
    const anchor = target.getBoundingClientRect();
    if (hasKeyboardFocus() && anchor.bottom > 0 && anchor.top < window.innerHeight) position();
    else hide();
  }
  document.addEventListener("scroll", viewportChanged, true);
  window.addEventListener("resize", viewportChanged);
  return hide;
}

const hideTooltip = initTooltips();

function scriptWindowKey(path) {
  return path.replaceAll("\\", "/").toLowerCase();
}

function scriptRunLabel(path, count) {
  const name = path.split(/[\\/]/).at(-1);
  const label = t("runScriptNamed", {name});
  return count ? `${label} · ${t("scriptWindowCount", {count})}` : label;
}

// Keep a reply visible after WT's foreground read receipt, until the row is actually visited.
const hasWindowReply = row => !row.closed && (row.unreadReply || row.workState === "done");

function taskbarCounts(rows) {
  const counts = {working:0, attention:0, unknown:0, unread:0};
  for (const row of rows) {
    if (row.closed) continue;
    if (hasWindowReply(row)) counts.unread++;
    if (["working", "attention", "unknown"].includes(row.workState)) counts[row.workState]++;
  }
  return counts;
}

// Chrome's app window uses its page icon for both native icon sizes.
const taskbarStatus = (() => {
  const link = $('link[rel="icon"]');
  const original = link.getAttribute("href");
  const app = new URLSearchParams(location.search).get("workbench") === "app";
  // At shorter intervals Chrome coalesces native icon updates and skips frames.
  const frameCount = 8, frameDelay = 265;
  let counts, offline = false, lastIcon = "idle:0:0", stopClock;
  const palette = {
    working: ["#63eaff","#009df6","#062e65"],
    done: ["#96ffc0","#1dde86","#024530"],
    attention: ["#ffe582","#ffa414","#522300"],
    unknown: ["#dce6f4","#8ca0b9","#243550"],
    offline: ["#b1bdce","#64758b","#19293f"],
  };

  function draw(phase, unread, frame) {
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = 96;
    const ctx = canvas.getContext("2d");
    if (!ctx?.roundRect) return original;
    const [light, dark, ink] = palette[phase];
    const bg = ctx.createLinearGradient(0, 0, 68, 96);
    bg.addColorStop(0, light);
    bg.addColorStop(1, dark);
    ctx.lineCap = ctx.lineJoin = "round";
    ctx.beginPath();
    ctx.roundRect(2, 2, 92, 92, 21);
    ctx.fillStyle = bg;
    ctx.fill();
    ctx.strokeStyle = ink;
    ctx.fillStyle = ink;
    ctx.save();
    if (frame !== undefined) {
      // Keep the symbol and counter still. The two contrasting arcs remain
      // distinguishable on a 16px taskbar, even with a reply badge.
      const center = unread ? 34 : 48;
      ctx.translate(center, center);
      const angle = (2 * frame / frameCount - .5) * Math.PI;
      ctx.lineWidth = unread ? 10 : 12;
      for (const [offset, color] of [[0, ink], [Math.PI, "#fff"]]) {
        ctx.beginPath();
        ctx.arc(0, 0, unread ? 23 : 34, angle + offset, angle + offset + Math.PI * .77);
        ctx.strokeStyle = color;
        ctx.stroke();
      }
      ctx.strokeStyle = ink;
      if (unread) ctx.scale(.8, .8);
    } else {
      ctx.lineWidth = 6;
      ctx.stroke(new Path2D(unread ? "M10 47V17Q10 9 19 9H53" : "M13 54V23Q13 13 23 13H58"));
      ctx.beginPath();
      ctx.roundRect(unread ? 20 : 25, unread ? 20 : 25, 57, 56, 10);
      ctx.stroke();
      ctx.translate(unread ? 37 : 54, unread ? 37 : 53);
      if (unread) ctx.scale(.8,.8);
    }
    ctx.lineWidth = 7;
    if (phase === "working") {
      ctx.fill(new Path2D("M-9 -15L15 0L-9 15Z"));
    } else if (phase === "done") {
      ctx.stroke(new Path2D("M-13 0L-4 9L13 -10"));
    } else if (phase === "attention") {
      ctx.stroke(new Path2D("M0 -14V2M0 13v.1"));
    } else if (phase === "unknown") {
      ctx.stroke(new Path2D("M-9 -7C-9 -18 10 -18 10 -7C10 0 0 -1 0 4M0 14v.1"));
    } else {
      ctx.stroke(new Path2D("M-10 -10L10 10M-10 10L10 -10"));
    }
    ctx.restore();
    if (unread) {
      const wide = unread > 9;
      ctx.beginPath();
      ctx.roundRect(wide ? 29 : 42, 42, wide ? 65 : 52, 52, 26);
      ctx.fillStyle = "#64ff9e";
      ctx.fill();
      ctx.strokeStyle = "#003c2e";
      ctx.lineWidth = 4;
      ctx.stroke();
      ctx.fillStyle = "#002d23";
      ctx.font = "900 " + (wide ? 34 : 44) + "px Arial, sans-serif";
      ctx.textAlign = "center";
      ctx.fillText(wide ? "9+" : String(unread), wide ? 62 : 68, wide ? 80 : 84);
    }
    return canvas.toDataURL("image/png");
  }

  function startClock(tick) {
    let worker, fallback;
    function usePageTimer() {
      worker?.terminate();
      fallback = setInterval(tick, frameDelay);
    }
    try {
      worker = new Worker("/static/js/taskbar-clock.js");
      worker.onmessage = () => { tick(); worker.postMessage(frameDelay); };
      worker.onerror = usePageTimer;
      worker.postMessage(frameDelay);
    } catch {
      usePageTimer();
    }
    return () => {
      if (worker) {
        worker.onmessage = worker.onerror = null;
        worker.terminate();
      }
      clearInterval(fallback);
    };
  }

  function displayIcon(phase, badge, animate) {
    const key = phase + ":" + badge + ":" + Number(animate);
    if (lastIcon === key) return;
    lastIcon = key;
    stopClock?.();
    stopClock = undefined;
    if (!animate) {
      link.sizes = phase === "idle" ? "any" : "96x96";
      link.setAttribute("href", phase === "idle" ? original : draw(phase, badge));
      return;
    }
    // Cache just one cycle for this status. WT title changes do not restart it.
    const frames = [];
    let frame = 0;
    function advance() {
      frames[frame] ??= draw(phase, badge, frame);
      link.setAttribute("href", frames[frame]);
      frame = (frame + 1) % frameCount;
    }
    link.sizes = "96x96";
    advance();
    stopClock = startClock(advance);
  }

  function paint() {
    const {working, attention, unknown, unread} = counts || taskbarCounts([]);
    const phase = offline ? "offline" : attention ? "attention" : working ? "working" :
      unknown ? "unknown" : unread ? "done" : "idle";
    const badge = offline ? 0 : Math.min(10, unread);
    displayIcon(phase, badge, !offline && working > 0);
    const parts = [t("title") + (app && location.port !== "18765" ? " [" + location.port + "]" : "")];
    if (app && offline) parts.push(t("taskbarDisconnected"));
    else if (app && counts) {
      for (const key of ["attention", "unread", "working", "unknown"]) {
        if (counts[key]) parts.push(t(key === "unread" ? "taskbarUnread" : "windowTask." + key) + " " + counts[key]);
      }
    }
    const title = parts.join(" · ");
    if (document.title !== title) document.title = title;
  }
  return {
    update(rows) { counts = taskbarCounts(rows); offline = false; paint(); },
    disconnected() { offline = true; paint(); },
    paint,
  };
})();

function initScriptWindows() {
  const template = $("#script-windows-template");
  const panelViews = new Map();
  let panels = new Map(), panelTab;
  let windows = new Map();
  const index = new Map(), streamIcons = new Map();
  let deferredDraw = false;
  let preview, active, timer, stream, streamToken, drag, restored;
  let pendingComposer;
  let activeComposer;
  let composerSequence = 0;
  let composerRequest = Promise.resolve();
  let rowPress, windowDrag;
  let sequence = 0;
  let windowOrder = {};
  let emojiCatalog;
  const iconUrls = new Map();
  function iconImageUrl(pixels) {
    if (typeof pixels !== "string" || pixels.length !== 8536) return "";
    if (iconUrls.has(pixels)) return iconUrls.get(pixels);
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = 40;
    const context = canvas.getContext("2d");
    if (!context) return "";
    try {
      const image = Uint8ClampedArray.from(atob(pixels), char => char.charCodeAt(0));
      context.putImageData(new ImageData(image, 40, 40), 0, 0);
      const url = canvas.toDataURL();
      if (iconUrls.size >= 64) iconUrls.clear();
      iconUrls.set(pixels, url);
      return url;
    } catch {
      return "";
    }
  }
  function windowSymbol(row) {
    const image = iconImageUrl(row?.iconImage);
    return image ? `<img class="script-window-icon-image" src="${image}" alt="" draggable="false">` : escapeHtml(row?.emoji);
  }
  async function readWindowIcon(file) {
    const bitmap = await createImageBitmap(file);
    try {
      const canvas = document.createElement("canvas");
      canvas.width = canvas.height = 40;
      const context = canvas.getContext("2d");
      const scale = 40 / Math.max(bitmap.width, bitmap.height);
      const width = bitmap.width * scale;
      const height = bitmap.height * scale;
      context.imageSmoothingQuality = "high";
      context.drawImage(bitmap, (40 - width) / 2, (40 - height) / 2, width, height);
      return btoa(String.fromCharCode(...context.getImageData(0, 0, 40, 40).data));
    } finally {
      bitmap.close();
    }
  }
  async function emojiPreview(glyph) {
    if (!glyph) return "";
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = 40;
    const context = canvas.getContext("2d");
    if (!context) return "";
    try { await document.fonts.load('28px "Workbench Emoji"', glyph); } catch {}
    context.font = '28px "Workbench Emoji", "Segoe UI Emoji", sans-serif';
    context.textAlign = "center";
    context.textBaseline = "middle";
    context.fillText(glyph, 20, 21, 38);
    return btoa(String.fromCharCode(...context.getImageData(0, 0, 40, 40).data));
  }
  const sessions = file => {
    const key = scriptWindowKey(file);
    const rows = windows.get(key) || [];
    const order = new Map((windowOrder[key] || []).map((id, index) => [id, index]));
    return [...rows].sort((a, b) => (order.get(a.id) ?? order.size) - (order.get(b.id) ?? order.size));
  };
  const count = file => sessions(file).filter(row => !row.closed).length;
  const launch = control => control.closest(".script-launch");
  const controlFor = element => element.closest(".script-launch")?.querySelector("[data-terminal-script]");
  const badgeFor = control => $(".script-window-count", launch(control));
  const unreadControl = $("#unread-window-replies");
  const unreadWindows = () => [...windows.values()].flat().filter(hasWindowReply)
    .sort((first, second) => Math.max(second.replyAt || 0, second.workAt || 0) -
      Math.max(first.replyAt || 0, first.workAt || 0));
  const taskIcons = {working: "activity", done: "check", attention: "alert", unknown: "help"};
  let elapsedTimer;
  function updateWorkTimes() {
    clearTimeout(elapsedTimer);
    if (document.hidden) return;
    const clocks = $$(".script-window-work time");
    for (const clock of clocks) {
      const seconds = Math.max(0, Math.floor((Date.now() - Number(clock.dataset.since)) / 1000));
      const parts = [Math.floor(seconds / 60) % 60, seconds % 60];
      if (seconds >= 3600) parts.unshift(Math.floor(seconds / 3600));
      const label = parts.map(n => String(n).padStart(2, "0")).join(":");
      if (clock.textContent !== label) clock.textContent = label;
    }
    if (clocks.length) elapsedTimer = setTimeout(updateWorkTimes, 1000);
  }
  function workBadge(row, phase, name) {
    if (row.closed) return "";
    const id = escapeHtml(row.id);
    if (!phase) return row.unreadReply ? '<button type="button" class="script-window-reply" data-view-window-reply="' +
      id + '"' + tooltipAttributes(t("viewWindowReplyNamed",{name})) + '>' + escapeHtml(t("windowUnreadReply")) + '</button>' : "";
    const timer = phase === "working" && Number.isSafeInteger(row.workAt) ?
      '<time data-since="' + row.workAt + '"></time>' : "";
    const body = icon(taskIcons[phase]) + escapeHtml(t("windowTask." + phase)) + timer;
    const hint = tooltipAttributes(t("windowTaskHint." + (phase === "working" && row.workMatched ? "matched" : phase), {name}));
    if (phase === "working") return '<span class="script-window-work"' + hint + '>' + body + '</span>';
    const attr = phase === "done" ? "data-view-window-reply" : "data-inspect-window";
    return '<button type="button" class="script-window-work" ' + attr + '="' + id + '"' + hint + '>' + body + '</button>';
  }

  async function viewWindowReply(id) {
    try {
      const result = await request("agent-script", {operation: "view-window-reply", id, workAt:index.get(id)?.workAt});
      if (!result.focused) toast(t("agentWindowFlashing"));
    } catch (error) {
      toast(errorText(error), true);
    }
  }
  unreadControl.addEventListener("click", () => {
    const reply = unreadWindows()[0];
    if (reply) viewWindowReply(reply.id);
  });
  const columnEdge = control => (control.closest(".entry-files") || control.closest(".script-record")).getBoundingClientRect().left;
  const useBottom = control => innerWidth <= 760 || columnEdge(control) < 262;
  const storageKey = () => `proxy-manager-window-panels:${state.configPath}${panelTab === "nodes" ? "" : ":" + panelTab}`;
  const orderKey = () => `proxy-manager-window-order:${state.configPath}`;
  const searchText = value => String(value ?? "").normalize("NFKC").toLowerCase().replace(/[\ufe0e\ufe0f]/g, "").replaceAll("\\", "/");

  function moveWindow(panel, source, target, after) {
    const order = sessions(panel.file).map(row => row.id);
    if (source === target || !order.includes(source) || !order.includes(target)) return;
    order.splice(order.indexOf(source), 1);
    order.splice(order.indexOf(target) + Number(after), 0, source);
    windowOrder[panel.key] = order;
    try { localStorage.setItem(orderKey(), JSON.stringify(windowOrder)); } catch {}
    draw(panel);
  }

  function remember() {
    try {
      sessionStorage.setItem(storageKey(), JSON.stringify([...panels.values()].filter(panel => panel.fixed)
        .map(({file, agent, left, top, bottom, width, height, search}) =>
          ({file, agent, left, top, bottom, width, height, query: search.value}))));
    } catch {}
  }

  function syncControls(changed) {
    const unread = unreadWindows();
    unreadControl.classList.toggle("hidden", !unread.length);
    if (unread.length) {
      setLabel(unreadControl, t("unreadWindowReplies", {count: unread.length}));
      unreadControl.dataset.tooltip = t("openNewestWindowReply");
    }
    for (const control of $$("[data-terminal-script]")) {
      if (changed && !changed.has(scriptWindowKey(control.dataset.id))) continue;
      const badge = badgeFor(control);
      const number = count(control.dataset.id);
      const history = sessions(control.dataset.id).length - number;
      const newReplies = sessions(control.dataset.id).filter(hasWindowReply).length;
      const panel = panels.get(scriptWindowKey(control.dataset.id));
      badge.textContent = number || (history ? "0" : "");
      badge.hidden = !number && !history;
      badge.classList.toggle("has-history", !number && history > 0);
      badge.classList.toggle("has-unread", newReplies > 0);
      const windowLabel = history ? t("showWindowHistory", {count: number, history}) : t("showScriptWindows", {count: number});
      badge.setAttribute("aria-label", newReplies ? `${windowLabel} · ${t("unreadWindowReplies", {count: newReplies})}` : windowLabel);
      badge.setAttribute("aria-pressed", !!panel?.fixed);
      control.setAttribute("aria-label", scriptRunLabel(control.dataset.id, number));
      for (const element of [control, badge]) {
        element.setAttribute("aria-expanded", !!panel);
        if (panel) element.setAttribute("aria-controls", panel.element.id);
        else element.removeAttribute("aria-controls");
      }
    }
  }

  function cancelClose() {
    clearTimeout(timer);
    timer = null;
  }

  function raise(panel) {
    if (active === panel) return;
    active?.element.classList.remove("is-front");
    active = panel;
    panel.element.classList.add("is-front");
    panel.element.style.zIndex = String(32 + sequence++);
  }

  function close(panel, restoreFocus = false) {
    if (preview === panel) {
      preview = null;
      cancelClose();
    }
    if (active === panel) active = null;
    if (drag?.panel === panel) drag = null;
    if (windowDrag?.panel === panel) windowDrag = null;
    panels.delete(panel.key);
    panel.element.remove();
    syncControls();
    if (panel.fixed) remember();
    if (!restoreFocus) return;
    const control = $$("[data-terminal-script]").find(item => scriptWindowKey(item.dataset.id) === panel.key &&
      item.getClientRects().length);
    if (control) {
      // Return focus without reopening the preview that was just dismissed.
      suppressFocus = true;
      (badgeFor(control).hidden ? control : badgeFor(control)).focus({preventScroll: true});
      suppressFocus = false;
    }
  }

  let suppressFocus = false;
  const hide = () => { if (preview) close(preview); };

  function place(panel) {
    const {element, anchor} = panel;
    if (!panel.fixed) {
      if (!anchor?.isConnected || useBottom(anchor)) return close(panel);
      const box = anchor.getBoundingClientRect();
      if (box.bottom <= 0 || box.top >= innerHeight) return close(panel);
      const edge = columnEdge(anchor);
      const width = Math.min(500, edge - 14);
      element.style.width = `${width}px`;
      element.style.left = `${edge - width - 6}px`;
      element.style.top = `${Math.max(8, Math.min(box.top - 4, innerHeight - element.offsetHeight - 8))}px`;
      return;
    }
    const bottom = panel.bottom || innerWidth <= 760;
    const resized = !bottom && Number.isFinite(panel.width) && Number.isFinite(panel.height);
    element.classList.toggle("is-bottom", bottom);
    element.classList.toggle("is-resized", resized);
    element.style.width = resized ? `${Math.min(panel.width, document.documentElement.clientWidth - 16)}px` : "";
    element.style.height = resized ? `${Math.min(panel.height, innerHeight - 16)}px` : "";
    if (bottom) {
      element.style.removeProperty("left");
      element.style.removeProperty("top");
    } else {
      element.style.left = `${Math.max(8, Math.min(panel.left, document.documentElement.clientWidth - element.offsetWidth - 8))}px`;
      element.style.top = `${Math.max(8, Math.min(panel.top, innerHeight - element.offsetHeight - 8))}px`;
    }
  }

  function resizePanel(panel, bounds, dx, dy) {
    pin(panel);
    Object.assign(panel, {
      bottom: false, left: bounds.left, top: bounds.top,
      width: Math.max(340, Math.min(bounds.width + dx, document.documentElement.clientWidth - 16)),
      height: Math.max(260, Math.min(bounds.height + dy, innerHeight - 16)),
    });
    place(panel);
  }

  function pin(panel) {
    if (panel.fixed) return;
    const bounds = panel.element.getBoundingClientRect();
    Object.assign(panel, {fixed: true, bottom: useBottom(panel.anchor), left: bounds.left, top: bounds.top, anchor: null});
    if (preview === panel) preview = null;
    cancelClose();
    panel.pinButton.setAttribute("aria-pressed", "true");
    place(panel);
    syncControls();
    remember();
  }

  function finishRowPress(press) {
    if (rowPress !== press) return;
    rowPress = null;
    if (press.redraw && press.panel.element.isConnected) draw(press.panel);
  }

  function beginRowPress(panel, input) {
    if (rowPress && rowPress.panel !== panel) finishRowPress(rowPress);
    rowPress = {panel, input, redraw: rowPress?.redraw};
  }

  function releaseRowPress(input) {
    const press = rowPress;
    if (!press || press.input !== input) return;
    // The browser dispatches click after pointerup or Space keyup.
    requestAnimationFrame(() => finishRowPress(press));
  }

  function draw(panel, changed) {
    // Keep the button and its position intact until the in-progress activation ends.
    if (windowDrag?.panel === panel) return;
    if (rowPress?.panel === panel) {
      rowPress.redraw = true;
      return;
    }
    const {element, list, editor, file, search} = panel;
    const allRows = sessions(file);
    const terms = searchText(search.value).trim().split(/\s+/).filter(Boolean);
    const rows = allRows.filter(row => {
      const fields = [row.title, row.alias, row.emoji, row.cwd, row.agentCwd].map(searchText);
      return terms.every(term => fields.some(field => field.includes(term)));
    });
    const focused = list.contains(document.activeElement) ? document.activeElement : null;
    const scroll = list.scrollTop;
    if (panel.editing && !allRows.some(row => row.id === panel.editing)) {
      panel.editing = null;
      panel.closeEmojiCatalog?.();
      editor.classList.add("hidden");
    }
    const view = document.createElement("template");
    const previous = new Map($$("[data-window-record-id]", list).map(row => [row.dataset.windowRecordId, row]));
    // A title change can also make a row enter or leave the filtered list.
    if ((previous.size > 1) !== (rows.length > 1)) changed = null;
    view.innerHTML = rows.length ? rows.map(row => {
      const id = escapeHtml(row.id);
      if (changed instanceof Set && !changed.has(row.id) && previous.has(row.id)) {
        return `<div data-reuse-id="${id}"></div>`;
      }
      const composing = !row.closed && row.id === (activeComposer || pendingComposer?.id);
      const status = t(row.closed ? "windowClosed" : composing ? "windowComposing" : row.foreground ? "windowForeground" : "windowBackground");
      const statusClass = row.closed ? " is-closed" :
        row.foreground ? " is-active is-foreground" : row.lastActive ? " is-active is-recent" : "";
      const name = row.alias || row.title;
      const phase = !row.closed && Object.hasOwn(taskIcons, row.workState) ? row.workState : "";
      const argsEditable = state.agentWindowArguments &&
        (row.canEditArguments || ["claude", "codex", "gemini", "antigravity"].includes(panel.agent));
      const directory = row.agentCwd || row.cwd;
      const pathSplit = directory ? Math.max(directory.lastIndexOf("\\"), directory.lastIndexOf("/")) + 1 : 0;
      const directoryText = directory ? `<span class="script-window-directory" dir="ltr"${tooltipAttributes(directory)}>
          <span>${escapeHtml(directory.slice(0, pathSplit))}</span><strong>${escapeHtml(directory.slice(pathSplit))}</strong>
        </span>` : "";
      const directoryButton = directory && state.agentWindowDirectoryLinks
        ? `<button type="button" class="icon-button script-window-directory-button" data-window-directory="${escapeHtml(directory)}"
            aria-label="${escapeHtml(t("openWindowDirectoryNamed", {path: directory}))}"${tooltipAttributes(`${t("openWindowDirectory")}\n${directory}`)}>${icon("folder")}</button>` : "";
      const contents = `
          <span class="script-window-label"><strong${tooltipAttributes(row.title)}>${escapeHtml(row.title).replaceAll("⠋", '<span class="wt-busy-glyph">⠋</span>')}</strong>${row.alias ? ` <small class="script-window-alias"${tooltipAttributes(row.alias)}>${escapeHtml(row.alias)}</small>` : ""}${row.draft ? `<span class="script-window-draft" role="img" aria-label="${escapeHtml(t("windowHasDraft"))}"${tooltipAttributes(t("windowHasDraft"))}></span>` : ""}</span>
          ${directoryText}
          ${row.arguments ? `<code class="script-window-arguments"${tooltipAttributes(row.arguments)}>${escapeHtml(row.arguments)}</code>` : ""}`;
      const open = `<button type="button" class="icon-button script-window-open" data-open-window="${id}" aria-label="${escapeHtml(t("openAgentWindowNamed", {name}))}"${tooltipAttributes(t("openAgentWindow"))}>${icon("power")}</button>`;
      const terminate = `<button type="button" class="icon-button script-window-terminate" data-terminate-window="${id}" aria-label="${escapeHtml(t("closeAgentWindowNamed", {name}))}"${tooltipAttributes(t("closeAgentWindow"))}>${icon("powerOff")}</button>`;
      const symbol = windowSymbol(row);
      const badge = symbol ? `<span class="script-window-emoji">${symbol}</span>` : "";
      return `<div class="script-window-row${statusClass}${phase ? " has-task task-" + phase : ""}${composing ? " is-composing" : ""}${directoryButton ? " has-directory-button" : ""}" data-window-record-id="${id}">
        ${badge || rows.length > 1 ? `<div class="script-window-rail">
          ${badge}
          ${rows.length > 1 ? `<button type="button" class="icon-button script-window-grip" data-order-window="${id}" draggable="true" aria-label="${escapeHtml(t("reorderAgentWindow", {name}))}">${icon("grip")}</button>` : ""}
        </div>` : ""}
        ${row.closed
          ? `<div class="script-window-info">${contents}</div>`
          : `<button type="button" id="${element.id}-window-${id}" class="script-window-focus" data-window-id="${id}"${composing || (!pendingComposer && row.lastActive) ? ' aria-current="true"' : ""}>${contents}</button>`}
        ${directoryButton}
        <div class="script-window-state-labels">
          ${workBadge(row, phase, name)}
          <span class="script-window-status">${escapeHtml(status)}</span>
        </div>
        <div class="script-window-buttons">
          ${state.windowMessages ? `<button type="button" class="icon-button wt-message-count" data-history-window="${id}" aria-label="${escapeHtml(t("wtHistoryCount", {count: row.messageCount || 0}))}"${tooltipAttributes(t("wtHistoryCount", {count: row.messageCount || 0}))}>${icon("chat")}${row.messageCount ? `<b>${row.messageCount > 99 ? "99+" : row.messageCount}</b>` : ""}</button>` : ""}
          ${row.closed ? open : state.agentWindowRecovery ? terminate : ""}
          ${state.agentWindowAliases ? `<button type="button" class="icon-button script-window-rename" data-rename-window="${id}" aria-label="${escapeHtml(t("renameAgentWindow", {name}))}"${tooltipAttributes(t("renameAgentWindow", {name}))}>${icon("edit")}</button>` : ""}
          ${argsEditable ? `<button type="button" class="icon-button script-window-rename${row.arguments ? " has-arguments" : ""}" data-edit-window-args="${id}" aria-label="${escapeHtml(t("editAgentWindowArguments"))}"${tooltipAttributes(t("editAgentWindowArguments"))}>${icon("terminal")}</button>` : ""}
          ${state.agentWindowArguments ? `<button type="button" class="icon-button script-window-terminate" data-forget-window="${id}" aria-label="${escapeHtml(t("forgetAgentWindow"))}"${tooltipAttributes(t("forgetAgentWindow"))}>${icon("trash")}</button>` : ""}
        </div>
      </div>`;
    }).join("") : `<p class="script-window-empty" role="status">${escapeHtml(t(terms.length ? "noMatchingScriptWindows" : "noOpenScriptWindows"))}</p>`;

    // Keep each row attached so live title updates cannot restart or cancel its state animation.
    const nextRows = Array.from(view.content.children, next => {
      if (next.dataset.reuseId) return previous.get(next.dataset.reuseId);
      const current = previous.get(next.dataset.windowRecordId);
      if (!current) return next;
      if (current.className !== next.className) {
        const gainedForeground = next.classList.contains("is-foreground") && !next.classList.contains("is-composing") &&
          !current.classList.contains("is-foreground");
        current.toggleAttribute("data-foreground-pulse", gainedForeground && !matchMedia("(prefers-reduced-motion: reduce)").matches);
        current.className = next.className;
      }
      if (current.innerHTML !== next.innerHTML) current.replaceChildren(...next.childNodes);
      return current;
    });
    const retained = new Set(nextRows);
    for (const row of Array.from(list.children)) {
      if (!retained.has(row)) row.remove();
    }
    nextRows.forEach((row, index) => {
      if (list.children[index] !== row) list.insertBefore(row, list.children[index] || null);
    });
    syncKeyboardWindow(panel);
    if ($(".script-window-work time",list)) updateWorkTimes();
    list.scrollTop = scroll;
    if (focused && document.activeElement !== focused) {
      const replacement = $$("button", list).find(button => Object.entries(focused.dataset)
        .some(([key, value]) => button.dataset[key] === value));
      (replacement || panel.closeButton).focus({preventScroll: true});
    }
    place(panel);
  }

  async function activateWindow(row, windowButton, event, opening, quoteId, quoteReply = false) {
    const id = row.id;
    if (opening) windowButton.disabled = true;
    let selection;
    try {
      const record = windowButton.closest(".script-window-row");
      const close = record?.querySelector("[data-terminate-window]");
      const bounds = (close || windowButton).getBoundingClientRect();
      const left = event.detail ? event.screenX - event.clientX : window.screenX;
      const top = event.detail ? event.screenY - event.clientY : window.screenY + window.outerHeight - window.innerHeight;
      const x = Math.round((left + bounds.right + 7) * devicePixelRatio);
      const y = Math.round((top + bounds.top) * devicePixelRatio);
      const rect = (record || windowButton).getBoundingClientRect();
      const below = Math.round((top + rect.bottom + 7) * devicePixelRatio);
      const clip = record?.closest(".script-windows-list")?.getBoundingClientRect() || rect;
      const rowBounds = record && event.detail ? [
        Math.floor((left + Math.max(rect.left, clip.left)) * devicePixelRatio),
        Math.floor((top + Math.max(rect.top, clip.top)) * devicePixelRatio),
        Math.ceil((left + Math.min(rect.right, clip.right)) * devicePixelRatio),
        Math.ceil((top + Math.min(rect.bottom, clip.bottom)) * devicePixelRatio),
      ] : undefined;
      if (!opening) {
        pendingComposer = selection = {id, sequence: ++composerSequence};
        panels.forEach(draw);
        setTimeout(() => {
          if (pendingComposer !== selection) return;
          pendingComposer = undefined;
          panels.forEach(draw);
        }, 1600);
      }
      if (opening) {
        await request("agent-script", {operation: "restore-window", id});
        toast(t("agentWindowRestoring"));
      } else {
        await wtHistory.flushDraft(id);
        const previewImage = await emojiPreview(row.emoji);
        const operation = composerRequest.then(() => {
          if (selection.sequence !== composerSequence) return;
          return request("agent-script", {operation: "compose-window", id, workAt:row.workAt, x, y, below, rowBounds, language, quoteId, quoteReply, emojiPreview: previewImage});
        });
        composerRequest = operation.catch(() => {});
        const result = await operation;
        if (result && selection.sequence === composerSequence && !result.focused) toast(t("agentWindowFlashing"));
      }
    } catch (error) {
      if (selection && pendingComposer === selection) {
        pendingComposer = undefined;
        panels.forEach(draw);
      }
      toast(errorText(error), true);
    }
    finally { if (opening) windowButton.disabled = false; }
  }

  function syncKeyboardWindow(panel, scroll = false) {
    const {list, search} = panel;
    let active;
    for (const row of $$(".script-window-row", list)) {
      const control = $("[data-window-id]", row);
      const selected = !!control && control.dataset.windowId === panel.keyboardWindow;
      row.classList.toggle("is-keyboard-choice", selected);
      if (selected) active = control;
    }
    if (!active) {
      search.removeAttribute("aria-activedescendant");
      return;
    }
    search.setAttribute("aria-activedescendant", active.id);
    if (scroll) {
      const item = active.closest(".script-window-row").getBoundingClientRect();
      const area = list.getBoundingClientRect();
      if (item.top < area.top) list.scrollTop -= area.top - item.top;
      else if (item.bottom > area.bottom) list.scrollTop += item.bottom - area.bottom;
    }
  }

  function createPanel(file, agent, parent, options) {
    const element = template.content.firstElementChild.cloneNode(true);
    element.id = `script-window-panel-${++sequence}`;
    const heading = $(".script-windows-heading", element);
    heading.textContent = file.split(/[\\/]/).at(-1);
    element.setAttribute("aria-label", heading.textContent);
    $(".script-windows-logo", element).innerHTML = agentLogo(agent) || icon("terminal");
    $(".script-window-path", element).textContent = scriptAbsolutePath(file);
    const list = $(".script-windows-list", element);
    const search = $(".script-window-search", element);
    const resize = $(".script-window-resize", element);
    const editor = $(".script-window-editor", element);
    const newButton = $("[data-new-window]", element);
    const pinButton = $("[data-pin-window-panel]", element);
    const closeButton = $("[data-close-window-panel]", element);
    const header = $(".script-windows-header", element);
    const panel = {key: scriptWindowKey(file), file, agent, element, list, editor, search, pinButton, closeButton, ...options};
    search.value = panel.query || "";
    search.placeholder = t("filterScriptWindows");
    search.setAttribute("aria-label", search.placeholder);
    search.setAttribute("aria-description", t("filterScriptWindowsKeyboard"));
    search.dataset.tooltip = t("filterScriptWindowsKeyboard");
    list.id = `${element.id}-results`;
    search.setAttribute("aria-controls", list.id);
    resize.dataset.tooltip = t("resizeScriptWindowPanel");
    resize.setAttribute("aria-label", resize.dataset.tooltip);
    search.addEventListener("input", () => {
      panel.keyboardWindow = undefined;
      list.scrollTop = 0;
      draw(panel);
      if (panel.fixed) remember();
    });
    search.addEventListener("keydown", event => {
      if (event.isComposing || !["ArrowUp", "ArrowDown", "Enter"].includes(event.key)) return;
      event.preventDefault();
      const choices = $$("[data-window-id]", list);
      if (!choices.length) return;
      const index = choices.findIndex(button => button.dataset.windowId === panel.keyboardWindow);
      if (event.key === "Enter") {
        (choices[index] || choices[0]).click();
        return;
      }
      const next = event.key === "ArrowDown" ? (index + 1) % choices.length :
        (index < 0 ? choices.length - 1 : (index - 1 + choices.length) % choices.length);
      panel.keyboardWindow = choices[next].dataset.windowId;
      syncKeyboardWindow(panel, true);
    });
    let sizing;
    resize.addEventListener("pointerdown", event => {
      if (event.button !== 0 || sizing) return;
      sizing = {pointer: event.pointerId, x: event.clientX, y: event.clientY, bounds: element.getBoundingClientRect()};
      resize.setPointerCapture(event.pointerId);
    });
    resize.addEventListener("pointermove", event => {
      if (sizing?.pointer !== event.pointerId) return;
      resizePanel(panel, sizing.bounds, event.clientX - sizing.x, event.clientY - sizing.y);
    });
    resize.addEventListener("lostpointercapture", () => {
      sizing = null;
      if (panel.fixed) remember();
    });
    resize.addEventListener("keydown", event => {
      const delta = {ArrowLeft: [-24, 0], ArrowRight: [24, 0], ArrowUp: [0, -24], ArrowDown: [0, 24]}[event.key];
      if (!delta) return;
      event.preventDefault();
      event.stopPropagation();
      resizePanel(panel, element.getBoundingClientRect(), ...delta);
      remember();
    });
    pinButton.innerHTML = icon("pin");
    closeButton.innerHTML = icon("close");
    newButton.innerHTML = icon("plus");
    newButton.dataset.tooltip = t("newAgentWindow");
    newButton.setAttribute("aria-label", t("newAgentWindow"));
    newButton.classList.toggle("hidden", !state.agentWindowRecovery);
    pinButton.setAttribute("aria-label", t("pinScriptWindowPanel"));
    closeButton.setAttribute("aria-label", t("closeScriptWindowPanel"));
    pinButton.setAttribute("aria-pressed", !!panel.fixed);
    $$("[data-i18n]", element).forEach(control => setLabel(control, t(control.dataset.i18n)));
    const aliasInput = editor.elements.alias;
    aliasInput.placeholder = t(aliasInput.dataset.placeholder);
    const emojiEditor = $(".script-window-emoji-editor", editor);
    const emojiInput = editor.elements.emoji;
    const emojiPresets = $(".script-window-emoji-presets", editor);
    const emojiDraft = $(".script-window-emoji-draft", editor);
    const iconFile = editor.elements.iconFile;
    const imagePreview = $(".script-window-image-preview", editor);
    const uploadIcon = $("[data-window-icon-upload]", editor);
    emojiInput.placeholder = t(emojiInput.dataset.placeholder);
    emojiPresets.setAttribute("aria-label", t("agentWindowEmoji"));
    const catalogToggle = $("[data-window-emoji-toggle]", editor);
    const catalogPanel = $(".script-window-emoji-picker", editor);
    const catalogGrid = $(".script-window-emoji-grid", editor);
    const catalogStatus = $("[role=status]", catalogPanel);
    const catalogSearch = editor.elements.emojiSearch;
    const catalogGroup = editor.elements.emojiGroup;
    const pages = $$("[data-emoji-page]", catalogPanel);
    let catalogIndex = 0;
    let catalogGroups;
    let savedEmoji = "";
    let savedIcon = "";
    let draftIcon = "";
    let pendingIconUpload;
    function updateEmojiSelection() {
      $$("[data-emoji-value]", emojiEditor).forEach(button => {
        button.setAttribute("aria-pressed", String(!draftIcon && button.dataset.emojiValue === emojiInput.value));
      });
      const url = iconImageUrl(draftIcon);
      if (url) imagePreview.src = url;
      else imagePreview.removeAttribute("src");
      imagePreview.classList.toggle("hidden", !url);
      emojiDraft.classList.toggle("hidden", emojiInput.value.trim() === savedEmoji && draftIcon === savedIcon);
    }
    function chooseEmoji(value) {
      if (!panel.editing) return;
      aliasError.textContent = "";
      pendingIconUpload = undefined;
      draftIcon = "";
      emojiInput.value = value;
      updateEmojiSelection();
    }
    emojiInput.addEventListener("input", () => {
      pendingIconUpload = undefined;
      if (emojiInput.value.trim()) draftIcon = "";
      updateEmojiSelection();
    });
    uploadIcon.addEventListener("click", () => iconFile.click());
    iconFile.addEventListener("change", async () => {
      const file = iconFile.files[0];
      iconFile.value = "";
      if (!file || !panel.editing) return;
      if (file.size > 10 * 1024 * 1024) {
        aliasError.textContent = t("agentWindowIconTooLarge");
        return;
      }
      const upload = pendingIconUpload = Symbol();
      aliasError.textContent = "";
      try {
        const image = await readWindowIcon(file);
        if (pendingIconUpload !== upload) return;
        draftIcon = image;
        emojiInput.value = "";
        updateEmojiSelection();
      } catch {
        if (pendingIconUpload === upload) aliasError.textContent = t("error.invalid_agent_window_icon");
      } finally {
        if (pendingIconUpload === upload) pendingIconUpload = undefined;
      }
    });
    const setCatalogVisible = visible => {
      catalogPanel.classList.toggle("hidden", !visible);
      element.classList.toggle("is-choosing-emoji", visible);
      catalogToggle.setAttribute("aria-expanded", String(visible));
      place(panel);
    };
    panel.closeEmojiCatalog = () => setCatalogVisible(false);
    const renderCatalog = () => {
      if (!catalogGroups || catalogPanel.classList.contains("hidden")) return;
      const terms = searchText(catalogSearch.value).trim().split(/\s+/).filter(Boolean);
      const source = catalogGroup.value ? catalogGroups[catalogGroup.value] : Object.values(catalogGroups).flat();
      const matches = source.filter(item => terms.every(term => searchText(item.join(" ")).includes(term)));
      const styles = getComputedStyle(element);
      const bottomPadding = parseFloat(styles.paddingBottom) + parseFloat(styles.borderBottomWidth);
      const controls = editor.offsetTop + editor.offsetHeight - catalogGrid.offsetHeight + bottomPadding;
      const cellStep = 34;
      const columns = Math.max(1, Math.floor((catalogGrid.clientWidth + 2) / cellStep));
      const rows = Math.max(1, Math.floor((innerHeight - 16 - controls + 2) / cellStep));
      const size = columns * rows;
      catalogIndex = Math.max(0, Math.min(catalogIndex, Math.ceil(matches.length / size) - 1));
      catalogGrid.style.setProperty("--emoji-columns", columns);
      const start = catalogIndex * size;
      const cell = document.createDocumentFragment();
      for (const [glyph, english, chinese] of matches.slice(start, start + size)) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "secondary";
        button.textContent = glyph;
        button.dataset.emojiValue = glyph;
        button.dataset.tooltip = language === "zh" && chinese ? chinese : english;
        button.setAttribute("aria-label", button.dataset.tooltip);
        cell.append(button);
      }
      catalogGrid.replaceChildren(cell);
      updateEmojiSelection();
      catalogStatus.textContent = matches.length
        ? t("agentWindowEmoji.results", {start: start + 1, end: Math.min(start + size, matches.length), count: matches.length})
        : t("agentWindowEmoji.empty");
      pages[0].disabled = catalogIndex === 0;
      pages[1].disabled = start + size >= matches.length;
      place(panel);
    };
    panel.resizeEmojiCatalog = renderCatalog;
    catalogToggle.addEventListener("click", async () => {
      if (!catalogPanel.classList.contains("hidden")) {
        setCatalogVisible(false);
        return;
      }
      setCatalogVisible(true);
      if (!catalogGroups) {
        catalogStatus.textContent = t("loading");
        try {
          emojiCatalog ||= fetch("/static/emoji-catalog.json").then(response => {
            if (!response.ok) throw new Error("emoji_catalog_unavailable");
            return response.json();
          }).catch(error => { emojiCatalog = undefined; throw error; });
          catalogGroups = (await emojiCatalog).groups;
          catalogGroup.replaceChildren(new Option(t("agentWindowEmoji.all"), ""));
          Object.keys(catalogGroups).forEach(group => {
            catalogGroup.add(new Option(t(`agentWindowEmoji.group.${group}`), group));
          });
        } catch {
          catalogStatus.textContent = t("agentWindowEmoji.loadFailed");
          return;
        }
      }
      if (catalogPanel.classList.contains("hidden") || !panel.editing) return;
      renderCatalog();
      catalogSearch.focus();
    });
    catalogSearch.placeholder = t(catalogSearch.dataset.placeholder);
    catalogSearch.setAttribute("aria-label", catalogSearch.placeholder);
    catalogGroup.setAttribute("aria-label", t("agentWindowEmoji.category"));
    for (const field of [catalogSearch, catalogGroup]) {
      field.addEventListener(field === catalogSearch ? "input" : "change", () => {
        catalogIndex = 0;
        renderCatalog();
      });
    }
    catalogSearch.addEventListener("keydown", event => {
      if (event.key === "Enter") {
        event.preventDefault();
        $("[data-emoji-value]", catalogGrid)?.click();
      }
    });
    catalogPanel.addEventListener("keydown", event => {
      if (event.key === "Escape") {
        event.stopPropagation();
        setCatalogVisible(false);
        catalogToggle.focus();
      }
    });
    pages.forEach(button => button.addEventListener("click", () => {
      catalogIndex += Number(button.dataset.emojiPage);
      renderCatalog();
    }));
    catalogGrid.addEventListener("click", event => {
      const button = event.target.closest("[data-emoji-value]");
      if (!button) return;
      chooseEmoji(button.dataset.emojiValue);
    });
    for (const [value, key] of [["🛠️", "dev"], ["🐛", "debug"], ["🧪", "test"], ["📚", "docs"],
      ["🚀", "release"], ["💡", "ideas"], ["", "clear"]]) {
      const control = document.createElement("button");
      control.type = "button";
      control.className = "secondary";
      const label = t(`agentWindowEmoji.${key}`);
      control.textContent = value || label;
      control.dataset.emojiValue = value;
      control.setAttribute("aria-label", label);
      control.dataset.tooltip = label;
      control.addEventListener("click", () => chooseEmoji(value));
      emojiPresets.append(control);
    }
    const aliasError = $(".form-error", editor);
    panels.set(panel.key, panel);
    parent.append(element);

    function finishEditing() {
      const key = panel.editArguments ? "editWindowArgs" : "renameWindow";
      const button = $$("button", list).find(item => item.dataset[key] === panel.editing);
      panel.editing = null;
      panel.pendingEdit = null;
      pendingIconUpload = undefined;
      setCatalogVisible(false);
      editor.classList.add("hidden");
      (button || closeButton).focus({preventScroll: true});
      place(panel);
    }

    element.addEventListener("pointerdown", () => raise(panel));
    element.addEventListener("focusin", () => raise(panel));
    list.addEventListener("animationend", event => {
      if (event.animationName === "script-window-foreground-pulse") event.target.removeAttribute("data-foreground-pulse");
    });
    element.addEventListener("keydown", event => {
      if (event.key !== "Escape" || event.isComposing) return;
      event.preventDefault();
      event.stopPropagation();
      if (event.target === search && search.value) {
        search.value = "";
        search.dispatchEvent(new Event("input"));
      } else if (panel.editing) finishEditing();
      else close(panel, true);
    });
    pinButton.addEventListener("click", () => pin(panel));
    closeButton.addEventListener("click", () => close(panel, true));
    newButton.addEventListener("click", async () => {
      newButton.disabled = true;
      try {
        const result = await request("agent-script", {operation: "run", file});
        if (result.managed === false) toast(t("agentWindowUnmanaged"));
      } catch (error) { toast(errorText(error), true); }
      finally { newButton.disabled = false; }
    });
    header.addEventListener("pointerdown", event => {
      if (event.button !== 0 || event.target.closest("button")) return;
      drag = {panel, pointer: event.pointerId, x: event.clientX, y: event.clientY, bounds: element.getBoundingClientRect()};
      header.setPointerCapture(event.pointerId);
    });
    header.addEventListener("pointermove", event => {
      if (drag?.panel !== panel || drag.pointer !== event.pointerId) return;
      const dx = event.clientX - drag.x;
      const dy = event.clientY - drag.y;
      if (!drag.moved && Math.hypot(dx, dy) < 4) return;
      drag.moved = true;
      pin(panel);
      panel.bottom = false;
      panel.left = drag.bounds.left + dx;
      panel.top = drag.bounds.top + dy;
      place(panel);
    });
    header.addEventListener("lostpointercapture", () => {
      if (drag?.panel !== panel) return;
      if (drag.moved) {
        const bounds = element.getBoundingClientRect();
        panel.left = bounds.left;
        panel.top = bounds.top;
        remember();
      }
      drag = null;
    });
    $("[data-cancel-window-alias]", editor).addEventListener("click", finishEditing);
    editor.addEventListener("submit", async event => {
      event.preventDefault();
      const id = panel.editing;
      const edit = panel.pendingEdit;
      const submit = $('button[type="submit"]', editor);
      if (!id || submit.disabled || pendingIconUpload) return;
      if (panel.argumentTemplate && /^(?:resume|--resume)\s+UUID(?:\s|$)/.test(aliasInput.value.trimStart())) {
        aliasError.textContent = t("agentWindowReplaceUUID");
        const index = aliasInput.value.indexOf("UUID");
        aliasInput.focus();
        aliasInput.setSelectionRange(index, index + 4);
        return;
      }
      submit.disabled = true;
      aliasError.textContent = "";
      try {
        const update = panel.editArguments
          ? {operation: "save-window-arguments", id, arguments: aliasInput.value}
          : {operation: "rename-window", id, alias: aliasInput.value};
        if (!panel.editArguments && (emojiInput.value.trim() !== savedEmoji || draftIcon !== savedIcon)) {
          update.emoji = emojiInput.value.trim();
          update.iconImage = draftIcon;
        }
        await request("agent-script", update);
        if (panel.pendingEdit === edit && panel.editing === id && element.isConnected) finishEditing();
      } catch (error) {
        if (panel.pendingEdit === edit && panel.editing === id) aliasError.textContent = errorText(error);
      } finally { submit.disabled = false; }
    });
    list.addEventListener("pointerdown", event => {
      if (event.isPrimary && event.button === 0 && event.target.closest("button")) {
        beginRowPress(panel, event.pointerId);
      }
    });
    list.addEventListener("keydown", event => {
      const grip = event.target.closest("[data-order-window]");
      if (grip && ["ArrowUp", "ArrowDown"].includes(event.key)) {
        event.preventDefault();
        event.stopPropagation();
        const rows = sessions(file);
        const id = grip.dataset.orderWindow;
        const after = event.key === "ArrowDown";
        const target = rows[rows.findIndex(row => row.id === id) + (after ? 1 : -1)];
        if (target) moveWindow(panel, id, target.id, after);
        return;
      }
      if (event.code === "Space" && !event.repeat && event.target.closest("button")) {
        beginRowPress(panel, event.code);
      }
    });
    list.addEventListener("dragstart", event => {
      const grip = event.target.closest("[data-order-window]");
      if (!grip) return;
      windowDrag = {panel, id: grip.dataset.orderWindow};
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData("text/plain", windowDrag.id);
      grip.closest(".script-window-row").classList.add("is-dragging");
      cancelClose();
    });
    function markDrop(event) {
      if (windowDrag?.panel !== panel) return;
      const target = event.target.closest("[data-window-record-id]");
      $(".drop-before, .drop-after", list)?.classList.remove("drop-before", "drop-after");
      if (!target || target.dataset.windowRecordId === windowDrag.id) return;
      const {top, height} = target.getBoundingClientRect();
      const after = event.clientY > top + height / 2;
      event.preventDefault();
      target.classList.add(after ? "drop-after" : "drop-before");
      return {id: target.dataset.windowRecordId, after};
    }
    list.addEventListener("dragover", markDrop);
    list.addEventListener("drop", event => {
      const target = markDrop(event);
      if (!target) return;
      const {id} = windowDrag;
      windowDrag = null;
      if (rowPress?.panel === panel) finishRowPress(rowPress);
      moveWindow(panel, id, target.id, target.after);
      draw(panel);
    });
    list.addEventListener("dragend", () => {
      if (windowDrag?.panel !== panel) return;
      windowDrag = null;
      draw(panel);
    });
    list.addEventListener("click", async event => {
      const history = event.target.closest("[data-history-window]");
      if (history) {
        event.stopPropagation();
        wtHistory.open(history.dataset.historyWindow, history);
        return;
      }
      const inspect = event.target.closest("[data-inspect-window]");
      if (inspect) {
        try {
          const result = await request("agent-script", {operation:"focus-window", id:inspect.dataset.inspectWindow});
          if (!result.focused) toast(t("agentWindowFlashing"));
        } catch (error) { toast(errorText(error), true); }
        return;
      }
      const reply = event.target.closest("[data-view-window-reply]");
      if (reply) {
        await viewWindowReply(reply.dataset.viewWindowReply);
        return;
      }
      const directory = event.target.closest("[data-window-directory]");
      if (directory) {
        const id = directory.closest("[data-window-record-id]").dataset.windowRecordId;
        try {
          await request("agent-script", {operation: "open-window-directory", id, directory: directory.dataset.windowDirectory});
        } catch (error) {
          toast(errorText(error), true);
        }
        return;
      }
      const rename = event.target.closest("[data-rename-window]");
      const argumentsButton = event.target.closest("[data-edit-window-args]");
      if (rename || argumentsButton) {
        const row = sessions(file).find(item => item.id === (argumentsButton?.dataset.editWindowArgs || rename?.dataset.renameWindow));
        if (!row) return;
        pin(panel);
        const edit = Symbol();
        panel.pendingEdit = edit;
        let value = row.alias || "";
        if (argumentsButton) {
          try {
            value = (await request("agent-script", {operation: "get-window-arguments", id: row.id})).arguments;
          } catch (error) { toast(errorText(error), true); return; }
        }
        if (panel.pendingEdit !== edit || !element.isConnected || !sessions(file).some(item => item.id === row.id)) return;
        panel.editing = row.id;
        panel.editArguments = !!argumentsButton;
        panel.argumentTemplate = argumentsButton && !value.trim() ? WINDOW_ARGUMENT_TEMPLATES[panel.agent] || "" : "";
        const label = $("[data-i18n]", editor);
        label.textContent = t(argumentsButton ? "editAgentWindowArguments" : label.dataset.i18n);
        aliasInput.maxLength = argumentsButton ? 4096 : 80;
        aliasInput.placeholder = t(argumentsButton ? "agentWindowArgumentsPlaceholder" : aliasInput.dataset.placeholder);
        aliasInput.value = panel.argumentTemplate || value;
        pendingIconUpload = undefined;
        draftIcon = savedIcon = row.iconImage || "";
        emojiInput.value = savedEmoji = draftIcon ? "" : row.emoji || "";
        updateEmojiSelection();
        setCatalogVisible(false);
        emojiEditor.classList.toggle("hidden", !!argumentsButton);
        $(".script-window-args-hint", editor).classList.toggle("hidden", !argumentsButton);
        aliasError.textContent = "";
        editor.classList.remove("hidden");
        place(panel);
        aliasInput.focus();
        if (panel.argumentTemplate) {
          const index = panel.argumentTemplate.indexOf("UUID");
          aliasInput.setSelectionRange(index, index + 4);
        } else aliasInput.select();
        return;
      }
      const forget = event.target.closest("[data-forget-window]");
      if (forget) {
        const row = sessions(file).find(item => item.id === forget.dataset.forgetWindow);
        if (!row) return;
        pin(panel);
        openAction(t("forgetAgentWindow"), t(row.closed ? "forgetClosedWindowConfirm" : "forgetOpenWindowConfirm", {name: row.alias || row.title}) + (row.messageCount ? "\n" + t("wtKeepMessages") : ""), async () => {
          await request("agent-script", {operation: "forget-window", id: row.id});
          windowOrder[panel.key] = (windowOrder[panel.key] || []).filter(id => id !== row.id);
          try { localStorage.setItem(orderKey(), JSON.stringify(windowOrder)); } catch {}
          toast(t("agentWindowForgotten"));
        }, true, "forgetAgentWindow");
        return;
      }
      const terminate = event.target.closest("[data-terminate-window]");
      if (terminate) {
        const row = sessions(file).find(item => item.id === terminate.dataset.terminateWindow);
        if (!row || row.closed) return;
        pin(panel);
        openAction(t("closeAgentWindow"), t("closeAgentWindowConfirm", {name: row.alias || row.title}), async () => {
          await request("agent-script", {operation: "close-window", id: row.id});
          toast(t("agentWindowCloseRequested"));
        }, true, "closeAgentWindow");
        return;
      }
      const windowButton = event.target.closest("[data-window-id], [data-open-window]") ||
        event.target.closest(".script-window-emoji")?.closest(".script-window-row").querySelector("[data-window-id]");
      if (!windowButton) return;
      const opening = !!windowButton.dataset.openWindow;
      const id = windowButton.dataset.openWindow || windowButton.dataset.windowId;
      const row = sessions(file).find(item => item.id === id);
      if (!row || !!row.closed !== opening) return;
      await activateWindow(row, windowButton, event, opening);
    });
    return panel;
  }

  window.addEventListener("pointerup", event => releaseRowPress(event.pointerId), true);
  window.addEventListener("pointercancel", event => releaseRowPress(event.pointerId), true);
  window.addEventListener("keyup", event => releaseRowPress(event.code), true);
  window.addEventListener("blur", () => {
    if (rowPress) finishRowPress(rowPress);
  });

  function show(control, fixed = false) {
    cancelClose();
    if (drag || windowDrag || (!fixed && useBottom(control))) return;
    const existing = panels.get(scriptWindowKey(control.dataset.id));
    if (existing) {
      if (fixed) {
        if (preview && preview !== existing) hide();
        pin(existing);
        raise(existing);
      } else if (preview && preview !== existing) hide();
      return existing;
    }
    hide();
    hideTooltip();
    const parent = control.closest("dialog") || document.body;
    const bounds = control.getBoundingClientRect();
    const offset = [...panels.values()].filter(panel => panel.fixed && panel.element.parentElement === parent).length % 5 * 19;
    const panel = createPanel(control.dataset.id, control.dataset.agent, parent, fixed ?
      {fixed: true, bottom: useBottom(control), left: Math.max(8, columnEdge(control) - 506 - offset), top: bounds.top - 4 + offset} :
      {anchor: control});
    if (!fixed) preview = panel;
    raise(panel);
    draw(panel);
    syncControls();
    if (fixed) remember();
    return panel;
  }

  function scheduleClose() {
    if (timer) return;
    timer = setTimeout(() => {
      timer = null;
      if (preview && !drag && !windowDrag && !preview.element.contains(document.activeElement) &&
          !launch(preview.anchor).querySelector(":focus-visible")) hide();
    }, 180);
  }

  document.addEventListener("pointerover", event => {
    if (preview?.element.contains(event.target)) cancelClose();
    const control = controlFor(event.target);
    if (control && event.pointerType !== "touch" && !control.disabled) show(control);
  });
  document.addEventListener("pointermove", event => {
    if (!preview || drag || event.pointerType === "touch") return;
    const source = launch(preview.anchor);
    if (source.contains(event.target) || preview.element.contains(event.target)) return cancelClose();
    const row = source.getBoundingClientRect();
    const panel = preview.element.getBoundingClientRect();
    if (event.clientX >= panel.right && event.clientX <= row.left &&
        event.clientY >= row.top && event.clientY <= row.bottom) cancelClose();
    else scheduleClose();
  });
  document.addEventListener("pointerout", event => {
    if (!preview || drag) return;
    const source = launch(preview.anchor);
    if ((source.contains(event.target) || preview.element.contains(event.target)) &&
        !source.contains(event.relatedTarget) && !preview.element.contains(event.relatedTarget)) scheduleClose();
  });
  document.addEventListener("focusin", event => {
    if (suppressFocus) return;
    const control = controlFor(event.target);
    if (control && event.target.matches(":focus-visible") && !control.disabled) show(control);
    else if (preview && !preview.element.contains(event.target) && !launch(preview.anchor).contains(event.target)) hide();
  });
  function closeOutside(event) {
    if (preview && !preview.element.contains(event.target) && !launch(preview.anchor).contains(event.target)) hide();
  }
  document.addEventListener("pointerdown", closeOutside);
  document.addEventListener("click", event => {
    const badge = event.target.closest("button.script-window-count");
    if (!badge) return closeOutside(event);
    const panel = show(controlFor(badge), true);
    if (!panel) return;
    if (event.detail === 0) ($("[data-window-id], [data-open-window]", panel.list) || panel.search).focus();
    else if (innerWidth > 760 && event.pointerType !== "touch") panel.search.focus({preventScroll: true});
  });
  document.addEventListener("close", event => {
    for (const panel of panels.values()) {
      if (panel.element.parentElement !== event.target) continue;
      if (!panel.fixed) close(panel);
      else {
        document.body.append(panel.element);
        place(panel);
      }
    }
  }, true);
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && preview) {
      event.preventDefault();
      hide();
    } else if (event.key === "ArrowDown") {
      const control = controlFor(event.target);
      if (!control || !sessions(control.dataset.id).length) return;
      event.preventDefault();
      const panel = show(control, true);
      if (panel) $("[data-window-id], [data-open-window]", panel.list)?.focus();
    }
  });
  document.addEventListener("scroll", event => {
    if (preview && !preview.element.contains(event.target)) place(preview);
  }, true);
  window.addEventListener("resize", () => panels.forEach(panel => {
    place(panel);
    panel.resizeEmojiCatalog?.();
  }));

  function applyWindowUpdate(event) {
    const reset = Array.isArray(event) || event.reset;
    const changedFiles = new Set(), changedRows = new Set();
    const oldComposer = activeComposer || pendingComposer?.id;
    let structural = reset, refreshBadges = reset;
    if (reset) { index.clear(); streamIcons.clear(); }
    for (const [key, image] of Object.entries(event.icons || {})) streamIcons.set(key, image);
    for (const id of event.removed || []) {
      const old = index.get(id);
      if (old) changedFiles.add(scriptWindowKey(old.file));
      index.delete(id);
      structural = refreshBadges = true;
    }
    for (const patch of Array.isArray(event) ? event : event.updates) {
      const old = index.get(patch.id);
      const row = {...old, ...patch};
      if ("iconKey" in patch) row.iconImage = streamIcons.get(patch.iconKey) || "";
      if (!old || old.file !== row.file) {
        if (old) changedFiles.add(scriptWindowKey(old.file));
        structural = true;
      }
      if (structural || old.closed !== row.closed || hasWindowReply(old) !== hasWindowReply(row)) refreshBadges = true;
      changedFiles.add(scriptWindowKey(row.file));
      changedRows.add(row.id);
      index.set(row.id, row);
    }
    const rows = [...index.values()];
    if (!Array.isArray(event)) rows.sort((a, b) => b.started - a.started || b.id.localeCompare(a.id));
    activeComposer = rows.find(row => row.composing)?.id;
    if (activeComposer && activeComposer === pendingComposer?.id) pendingComposer = undefined;
    windows = new Map();
    for (const session of rows) {
      const key = scriptWindowKey(session.file);
      if (!windows.has(key)) windows.set(key, []);
      windows.get(key).push(session);
    }
    taskbarStatus.update(rows);
    if (document.hidden) { deferredDraw = true; return; }
    if (refreshBadges) syncControls(reset ? null : changedFiles);
    const all = reset || oldComposer !== (activeComposer || pendingComposer?.id);
    for (const panel of panels.values()) {
      if (all || changedFiles.has(panel.key)) draw(panel, structural || all ? null : changedRows);
    }
    wtHistory.sync();
  }

  document.addEventListener("visibilitychange", () => {
    updateWorkTimes();
    if (!document.hidden && deferredDraw) {
      deferredDraw = false;
      syncControls();
      panels.forEach(draw);
      wtHistory.sync();
    }
  });

  function route() {
    if (!state?.agentWindows) return;
    if (restored === state.configPath && panelTab === tab) return;
    hide();
    for (const panel of panels.values()) {
      panel.savedScroll = panel.list.scrollTop;
      panel.element.remove();
    }
    active = drag = windowDrag = rowPress = null;
    if (restored !== state.configPath) {
      restored = state.configPath;
      panelViews.clear();
      windowOrder = Object.create(null);
      try {
        for (const [key, order] of Object.entries(JSON.parse(localStorage.getItem(orderKey()) || "{}"))) {
          if (Array.isArray(order)) windowOrder[key] = order;
        }
      } catch {}
    }
    panelTab = tab;
    panels = panelViews.get(tab) || new Map();
    if (panelViews.has(tab)) {
      for (const panel of panels.values()) {
        document.body.append(panel.element);
        draw(panel);
        panel.list.scrollTop = panel.savedScroll;
      }
    } else {
      panelViews.set(tab, panels);
      let saved;
      try { saved = JSON.parse(sessionStorage.getItem(storageKey())); } catch {}
      for (const item of Array.isArray(saved) ? saved : []) {
        if (typeof item?.file !== "string" || !Number.isFinite(item.left) || !Number.isFinite(item.top) ||
            panels.has(scriptWindowKey(item.file))) continue;
        draw(createPanel(item.file, item.agent, document.body,
          {fixed: true, left: item.left, top: item.top, bottom: !!item.bottom,
            width: item.width, height: item.height, query: typeof item.query === "string" ? item.query : ""}));
      }
    }
    syncControls();
  }

  function connect() {
    if (!state?.agentWindows) return;
    if (stream && streamToken === token) return;
    stream?.close();
    streamToken = token;
    const events = new EventSource(`/api/agent-windows?token=${encodeURIComponent(token)}&delta=1`);
    stream = events;
    events.onmessage = event => applyWindowUpdate(JSON.parse(event.data));
    events.onerror = () => {
      events.close();
      if (stream !== events) return;
      taskbarStatus.disconnected();
      setTimeout(() => {
        if (stream !== events) return;
        stream = null;
        if (!workbenchStopped && !workbenchFailures) connect();
      }, 3000);
    };
  }

  return {connect, route, hide, count, syncControls, activateWindow, windowSymbol, rows: () => [...windows.values()].flat()};
}

const scriptWindows = initScriptWindows();

function readPageView() {
  try {
    return JSON.parse(sessionStorage.getItem(`proxy-manager-view:${tab}`)) || {};
  } catch {
    return {};
  }
}

function rememberPageView() {
  try {
    const view = {query: $("#search").value, top: window.scrollY};
    if (tab === "nodes") view.filters = nodeFilters;
    sessionStorage.setItem(`proxy-manager-view:${tab}`, JSON.stringify(view));
  } catch {
    // The URL still preserves the page when browser storage is disabled.
  }
}

function restorePageInputs(view) {
  $("#search").value = typeof view.query === "string" ? view.query : "";
  if (tab === "nodes") {
    nodeFilters.region = FLAG_CODES.includes(view.filters?.region) ? view.filters.region : "";
    nodeFilters.status = NODE_TEST_STATUSES.includes(view.filters?.status) ? view.filters.status : "";
    $("#node-test-filter").value = nodeFilters.status;
  }
}

function restorePageScroll(view) {
  const current = tab;
  requestAnimationFrame(() => {
    if (tab === current) window.scrollTo(0, Number.isFinite(view.top) ? view.top : 0);
  });
}

function navigateToLocation() {
  const next = tabFromLocation();
  if (next === tab) return;
  rememberPageView();
  tab = next;
  const view = readPageView();
  restorePageInputs(view);
  render();
  restorePageScroll(view);
}

function testResultKey(id) {
  return `proxy-manager-test:${state.configPath}:${id}`;
}

function legacyTestResult(id) {
  try {
    const saved = JSON.parse(localStorage.getItem(testResultKey(id)));
    if (Number.isSafeInteger(saved?.at) && (saved.result || saved.error)) return saved;
  } catch {}
}

function readTestResult(id) {
  return nodeDisplay?.tests[id] || (!nodeMigration && legacyTestResult(id)) || undefined;
}

function acceptNodeDisplay(display) {
  if (!display || (nodeDisplay && display.version <= nodeDisplay.version)) return false;
  nodeDisplay = display;
  return true;
}

function legacyNodeOrder() {
  try {
    const order = JSON.parse(localStorage.getItem(nodeOrderKey()));
    if (Array.isArray(order)) return order;
  } catch {}
}

async function importBrowserNodeDisplay() {
  const marker = `proxy-manager-node-display-import:${state.configPath}`;
  if (nodeMigration === marker) return;
  try {
    if (localStorage.getItem(marker)) {
      nodeMigration = marker;
      return;
    }
  } catch {}
  const order = legacyNodeOrder();
  const records = state.entries.flatMap(({id}) => {
    const record = legacyTestResult(id);
    return record ? [[id, record]] : [];
  });
  if (order?.length || records.length) {
    for (let index = 0; index < Math.max(records.length, 1); index += 20) {
      const tests = Object.fromEntries(records.slice(index, index + 20));
      const {display} = await request("node-display", {operation: "import", order, tests});
      acceptNodeDisplay(display);
    }
  }
  nodeMigration = marker;
  try { localStorage.setItem(marker, "1"); } catch {}
}

async function syncNodeDisplay({renderUpdates = true} = {}) {
  if (syncingNodeDisplay) return;
  syncingNodeDisplay = true;
  const version = nodeDisplay?.version;
  try {
    await importBrowserNodeDisplay();
    const since = nodeDisplay?.version ?? "";
    const {display} = await request(`node-display?since=${since}`, undefined, AbortSignal.timeout(2500));
    if (renderUpdates && (savingNodeOrder || $(".node-group.is-dragging, #node-order-actions:popover-open"))) return;
    acceptNodeDisplay(display);
  } finally {
    syncingNodeDisplay = false;
    if (renderUpdates && version !== nodeDisplay?.version && tab === "nodes" &&
        !savingNodeOrder && !$(".node-group.is-dragging, #node-order-actions:popover-open")) refreshNodeTests();
  }
}

function t(key, params = {}) {
  let text = messages[key] || key;
  for (const [name, value] of Object.entries(params)) text = text.replaceAll(`{${name}}`, value);
  return text;
}

function errorText(error) {
  const key = `error.${error.code || "internal_error"}`;
  return `${t(key)}${error.detail ? `\n${error.detail}` : ""}`;
}

async function request(path, payload, signal, binary = false) {
  const options = {cache: "no-store", signal};
  if (payload !== undefined) {
    if (path === "window-messages" && payload.operation === "save-draft" && payload.text.length < 14000) options.keepalive = true;
    options.method = "POST";
    options.headers = {"Content-Type": "application/json", "X-Manager-Token": token};
    options.body = JSON.stringify({revision: state?.revision, ...payload});
  }
  let response = await fetch(`/api/${path}`, options);
  if (binary && response.ok) return response.blob();
  let result = await response.json();
  // The server rejects stale tokens before running any action.
  // Keep the original payload and revision when renewing a restarted session.
  if (options.method === "POST" && response.status === 403 && result.error === "forbidden") {
    await renewWorkbenchSession();
    options.headers["X-Manager-Token"] = token;
    response = await fetch(`/api/${path}`, options);
    if (binary && response.ok) return response.blob();
    result = await response.json();
  }
  if (!response.ok) {
    const error = new Error(result.error);
    error.code = result.error;
    error.detail = result.detail;
    throw error;
  }
  return result;
}

async function withBusy(task) {
  const loading = $("#loading");
  if (++busyCount === 1) {
    loading.classList.remove("hidden");
    loading.showModal();
  }
  try { return await task(); }
  finally {
    if (--busyCount === 0) {
      loading.close();
      loading.classList.add("hidden");
    }
  }
}

function toast(text, error = false) {
  const element = $("#toast");
  element.textContent = text;
  element.classList.toggle("error", error);
  element.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => element.classList.add("hidden"), error ? 12000 : 5000);
}

async function localize() {
  messages = await request(`i18n/${language}`);
  document.documentElement.lang = language === "zh" ? "zh-CN" : "en";
  taskbarStatus.paint();
  $$("[data-i18n]").forEach(el => setLabel(el, t(el.dataset.i18n)));
  // Chromium clones the selected option, including the old language, into selectedcontent.
  const historyAgent = $("#wt-agent");
  if (historyAgent.selectedIndex === 0 && supportsOptionGraphics(historyAgent)) {
    historyAgent.selectedIndex = -1;
    historyAgent.selectedIndex = 0;
  }
  const agentSelect = $("#environment-form").elements.agent;
  if (supportsOptionGraphics(agentSelect)) {
    for (const option of agentSelect.options) setOptionGraphic(option, agentLogo(option.value));
  }
  $$("[data-icon]:not([data-i18n])").forEach(el => { el.innerHTML = icon(el.dataset.icon); });
  $$("button.close").forEach(el => {
    el.innerHTML = icon("close");
    el.setAttribute("aria-label", t("close"));
  });
  $$("[data-placeholder]").forEach(el => { el.placeholder = t(el.dataset.placeholder); });
  $("#search").setAttribute("aria-label", t("search"));
  $("#minimize-terminals").dataset.tooltip = t("minimizeTerminalsPurpose");
  $("#terminal-policy").dataset.tooltip = t("terminalPolicyPurpose");
  renderTerminalPolicy();
  $("#language").value = language;
  $("#help-link").href = language === "en" ? "/help/en" : "/help";
  $("#project-version").dataset.tooltip = t("releaseNotes");
  $("#project-author").textContent = `@${AUTHOR}`;
  $("#project-author").href = `https://github.com/${AUTHOR}`;
  $("#project-author").dataset.tooltip = t("authorProfile");
  $("#project-contact").href = `${PROJECT_URL}/issues`;
  $("#project-contact").dataset.tooltip = t("contactAuthorHint");
  const email = $("#project-email");
  setLabel(email, AUTHOR_EMAIL);
  email.href = `mailto:${AUTHOR_EMAIL}`;
  email.dataset.tooltip = t("emailAuthorHint");
}

async function refresh({includeBrowser = true, signal} = {}) {
  state = await request("state", undefined, signal);
  if (state.nodeDisplay) {
    try { await syncNodeDisplay({renderUpdates: false}); }
    catch { toast(t("nodeDisplayUnavailable"), true); }
  }
  render();
  scriptWindows.connect();
  $("#all-wt-messages").classList.toggle("hidden", !state.windowMessages);
  if (includeBrowser) await refreshBrowserStatus();
}

function render() {
  if (!state) return;
  const minimizeTerminals = $("#minimize-terminals");
  minimizeTerminals.disabled = !state.agentWindows || minimizeTerminals.getAttribute("aria-busy") === "true";
  renderScriptAppButtons();
  const status = state.status;
  const statusLabel = status.error ? "statusUnknown" : !status.running ? "stopped" : status.pending ? "pending" : status.ready ? "running" : "notReady";
  $("#chain-status").textContent = t(statusLabel);
  $("#chain-status").className = status.ready && !status.pending ? "good" : "warn";
  $("#chain-detail").textContent = status.error ? t("statusReadError") : status.running ? `PID ${status.pids.join(", ")} · ${t("portCount", {count: status.ports.length})}` : t("chainNotStarted");
  const detail = $("#chain-detail");
  if (status.error) {
    detail.dataset.tooltip = status.error;
    detail.tabIndex = 0;
  } else {
    delete detail.dataset.tooltip;
    detail.removeAttribute("tabindex");
  }
  $("#node-count").textContent = new Set(state.nodes.map(node => node.addressKey || node.host)).size;
  $("#entry-count").textContent = state.entries.filter(e => e.kind === "terminal").length;
  renderUpstream();
  $("#config-path").textContent = state.configPath;
  const pending = $("#pending");
  const apply = $("#apply");
  const applyLocation = status.pending ? pending : $(".header-actions");
  if (apply.parentElement !== applyLocation) applyLocation.append(apply);
  pending.classList.toggle("hidden", !status.pending);
  const notices = [];
  if (state.unmanagedInbounds) notices.push(t("unmanagedNotice", {count: state.unmanagedInbounds}));
  if (status.error) notices.push(t("statusReadError"));
  if (!state.agentProfilePathInput) notices.push(t("agentManagerRestart"));
  if (!state.nodeWorkspace) notices.push(t("nodeManagerRestart"));
  else if (!state.nodeDetails) notices.push(t("nodeDetailsRestart"));
  if (tab === "agentEnvironments" && !state.agentDirectoryPicker) notices.push(t("agentEnvironmentRestart"));
  if (tab === "nodes" && !state.agentLaunchersOnly) notices.push(t("error.agent_launchers_restart"));
  $("#manager-notices").textContent = notices.join(" ");
  $("#manager-notices").classList.toggle("hidden", !notices.length);
  $$("[data-tab]").forEach(button => {
    const active = button.dataset.tab === tab;
    button.classList.toggle("active", active);
    if (active) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  });
  scriptWindows.route();
  wtHistory.route();
  if (tab === "wtHistory") {
    hideTooltip();
    scriptWindows.hide();
    return;
  }
  $("#panel-title").textContent = t(tab);
  $("#panel-caption").textContent = t(`${tab}Description`);
  $("#node-filters").classList.toggle("hidden", tab !== "nodes");
  $("#retry-failed").classList.toggle("hidden", tab !== "nodes");
  const environments = tab === "agentEnvironments";
  const supported = Array.isArray(state.agentEnvironments);
  $("#agent-scan").classList.toggle("hidden", !environments || !supported);
  $("#agent-register").classList.toggle("hidden", !environments || !state.agentDirectoryPicker);
  $("#add").classList.toggle("hidden", tab === "backups" || (environments && !state.agentDirectoryPicker));
  setLabel($("#add"), t(environments ? "newAgentEnvironment" : "addNode"));
  $("#search").placeholder = t(environments ? "agentEnvironmentSearch" : tab === "nodes" ? "nodeSearch" : "search");
  $("#search").setAttribute("aria-label", $("#search").placeholder);
  renderTable();
}

function button(action, id, label, {danger = false, iconOnly = false, params, busy = false, disabled = false, image} = {}) {
  const name = t(label, params);
  const labelAttrs = iconOnly ? ` aria-label="${escapeHtml(name)}"${tooltipAttributes(name)}` : "";
  const busyAttrs = busy ? ' aria-disabled="true" aria-busy="true"' : "";
  const graphic = applicationIcon(image) || icon(ACTION_ICONS[action]);
  return `<button type="button" class="${iconOnly ? "icon-button" : "text-button"}${danger ? " danger-text" : ""}" data-action="${action}" data-id="${escapeHtml(id)}"${labelAttrs}${busyAttrs}${disabled ? " disabled" : ""}>${graphic}${iconOnly ? "" : `<span>${escapeHtml(name)}</span>`}</button>`;
}

function hostPort(host, port) {
  return host.includes(":") ? `[${host}]:${port}` : `${host}:${port}`;
}

function nodeAddress(node) {
  return hostPort(node.host, node.port);
}

function protocolName(protocol) {
  return protocol === "socks" ? "SOCKS5" : "HTTP";
}

function testIsStale(record) {
  return !!record?.configRevision && record.configRevision !== state.configRevision;
}

function probeLabel(probe) {
  return probe.ok ? t("passed") : probe.ip ? t("exitMismatch", {ip: probe.expected}) : t("failed");
}

function probeLatency(probe) {
  return Number.isFinite(probe.latencyMs) && probe.latencyMs >= 0 ? `${probe.latencyMs} ms` : "";
}

function exitRegion(location) {
  if (typeof location !== "string" || !location) return "";
  const text = location.trim().normalize("NFKC").toLowerCase();
  return FLAG_REGION_NAMES.find(([name]) => text.startsWith(name) && /^(?:$|[\s,/|·])/.test(text.slice(name.length)))?.[1] || "";
}

function exitFlag(region, label = "") {
  if (!region) return "";
  const description = label ? ` role="img" aria-label="${escapeHtml(label)}"${tooltipAttributes(label)}` : ' aria-hidden="true"';
  return `<span class="test-exit-flag" data-region="${region}"${description}></span>`;
}

function positionExitFlag(flag) {
  const code = flag.dataset.region;
  const row = code.charCodeAt(0) - 65;
  const column = code.charCodeAt(1) - 65;
  flag.style.setProperty("--flag-row", row);
  flag.style.setProperty("--flag-column", column);
}

function headingExitRegion(records) {
  const observed = [...records.values()].filter(record => record?.result?.SOCKS?.ip || record?.result?.HTTP?.ip);
  const current = observed.filter(record => !testIsStale(record));
  const stale = !current.length;
  let ip = "";
  let code = "";
  for (const {result} of stale ? observed : current) {
    for (const probe of [result.SOCKS, result.HTTP]) {
      if (!probe?.ip) continue;
      if (!probe.ok || (ip && probe.ip !== ip)) return null;
      ip = probe.ip;
      const country = exitRegion(result.locations?.[ip]?.location || result.location);
      if (country && code && country !== code) return null;
      if (country) code = country;
    }
  }
  return code ? {code, stale} : null;
}

function entryPorts(entry, record) {
  return ["socks", "http"].map(protocol => {
    const port = entry[`${protocol}Port`];
    if (!port) return "";
    const name = protocolName(protocol);
    const address = hostPort(entry.localHost || "127.0.0.1", port);
    const compact = {iconOnly: true, params: {protocol: name, port: address}};
    const copy = entry.localEndpoints?.[protocol] ? button(`copy-${protocol}`, entry.id, "copyLocalPort", compact) : "";
    const edit = button(`edit-${protocol}`, entry.id, "editLocalPort", compact);
    const probe = record?.result?.[protocol === "socks" ? "SOCKS" : "HTTP"];
    const stale = testIsStale(record);
    const outcome = stale ? "" : record?.error ? "unverified" : probe ? probe.ok ? "passed" : "failed" : "";
    const statusIcon = outcome === "passed" ? "check" : outcome === "failed" ? "close" : "clock";
    const marker = outcome ? `<span class="port-test-marker" aria-hidden="true">${icon(statusIcon)}</span>` : "";
    const time = !stale && probe ? probeLatency(probe) : "";
    const detail = stale ? t("testConfigChanged") : record?.error ? errorText(record.error) :
      probe ? [probeLabel(probe), time, probe.error].filter(Boolean).join("\n") : "";
    const tooltip = detail ? `${name} ${address}\n${detail}` : address;
    const latency = time ? `<small class="port-latency"${tooltipAttributes(t("testLatencyHint"))}>${time}</small>` : "";
    return `<div class="copyable-port"${outcome ? ` data-test-outcome="${outcome}"` : ""}><span class="protocol-name">${name}${marker}</span><code class="port-value"${tooltipAttributes(tooltip, true)}>${escapeHtml(address)}</code><span class="port-controls">${edit}${copy}</span>${latency}</div>`;
  }).join("");
}

function canReuseSocks(entry) {
  return entry.kind === "socks" && entry.socksNoAuth && entry.localHost === "127.0.0.1";
}

function portAllocation(node, entry, allocation) {
  if (!allocation) return "";
  const httpOnly = allocation === "http";
  const label = httpOnly ? "addHttpPort" : entry ? "addLocalPortPair" : "addTerminalEntry";
  const control = button(httpOnly ? "add-http" : "add-port-pair", httpOnly ? entry.id : node.id, label, {iconOnly: true});
  const row = (protocol, action = "") => `<div class="unassigned-port"><span class="protocol-name">${protocol}</span><small>${t("portUnassigned")}</small>${action}</div>`;
  return (entry ? "" : row("SOCKS5")) + row("HTTP", control);
}

async function copyProxyText(text, label) {
  try {
    await navigator.clipboard.writeText(text);
    toast(t("proxyCopied", {item: label}));
  } catch {
    openAction(label, t("copyManually"), null);
    const field = document.createElement("input");
    field.type = "text";
    field.readOnly = true;
    field.value = text;
    field.setAttribute("aria-label", label);
    $("#action-detail").append(field);
    field.focus();
    field.select();
    $("#action-dialog").addEventListener("close", () => field.remove(), {once: true});
  }
}

function nodeScriptPairs() {
  const byFile = new Map();
  const byEntry = new Map(state.entries.map(entry => [entry.id, []]));
  for (const environment of state.agentEnvironments || []) {
    for (const script of environment.scripts) {
      const link = {environment, script, path: script.file};
      byFile.set(scriptWindowKey(script.file), link);
      byEntry.get(script.entryId)?.push(link);
    }
  }
  for (const entry of state.entries) {
    const pairs = new Map();
    for (const path of Object.values(entry.agentScripts || {})) {
      const key = scriptWindowKey(path);
      const link = byFile.get(key);
      const owner = link?.script.entryId;
      // The known entry takes precedence when two launcher prefixes overlap.
      if (owner && owner !== entry.id && byEntry.has(owner)) continue;
      pairs.set(key, {...link, path, listed: true});
    }
    // Keep scanned BATs in creation order, followed by catalog-only records.
    const registered = byEntry.get(entry.id).sort((a, b) =>
      a.script.created.localeCompare(b.script.created) || a.path.localeCompare(b.path));
    for (const link of registered) {
      const key = scriptWindowKey(link.path);
      if (!pairs.has(key)) pairs.set(key, link);
    }
    byEntry.set(entry.id, Array.from(pairs.values()));
  }
  return byEntry;
}

function renderEntryRows(node, entry, variants, pairs, allocation, record, identity) {
  const origin = variants > 1 ? `<small>${escapeHtml(nodeAddress(node))}</small>` : "";
  const allocate = portAllocation(node, entry, allocation);
  const ports = `<td class="entry-endpoints" rowspan="${Math.max(1, pairs.length)}" data-column="${escapeHtml(t("localAddressColumn"))}">${origin}${entry ? entryPorts(entry, record) : ""}${allocate}</td>`;
  const add = entry?.kind === "terminal" && state.agentProfilePathInput
    ? button("entry-agent", entry.id, "generateAgentScript", {iconOnly: true}) : "";
  return (pairs.length ? pairs : [null]).map((pair, index) => {
    const first = index === 0;
    const environment = pair?.environment;
    let label = "";
    if (environment) {
      const directory = environmentDirectory(environment);
      label = `<div class="entry-environment">${environmentLink(environment)}<small class="environment-path"${tooltipAttributes(directory)}>${escapeHtml(directory)}</small></div>`;
    } else if (entry?.kind === "terminal") {
      label = `<small>${t(pair ? "scriptEnvironmentUnknown" : "noLinkedAgentEnvironments")}</small>`;
    }
    let file = "";
    if (pair) {
      const status = pair.script?.status;
      const missing = status === "fileMissing";
      const warning = status && status !== "ready" ? `<small class="warn">${t("environmentScript." + status)}</small>` : "";
      const launcher = scriptRecord(pair.path, {stem: entry.launcherStem,
        agent: environment?.agent || entry.agentScriptAgents?.[pair.path], missing,
        removable: pair.listed && !missing && state.agentScriptDelete});
      file = `<div class="pair-file script-name">${launcher}${warning}</div>`;
    }
    const control = first ? add : "";
    return `<tr class="${first && identity ? "node-row " : ""}${first && entry ? "node-entry " : ""}${pair ? "script-pair" : ""}">
      ${first ? identity + ports : ""}
      <td class="entry-environments" data-column="${escapeHtml(t("linkedAgentEnvironments"))}">${label}</td>
      <td class="entry-files" data-column="${escapeHtml(t("agentLauncherColumn"))}">${control || file ? `<div class="entry-launchers">${control}${file}</div>` : ""}</td></tr>`;
  }).join("");
}

function testTime(record, full = false) {
  const date = new Date(record.at);
  const time = {month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23"};
  if (full) {
    Object.assign(time, {year: "numeric", second: "2-digit"});
  }
  return date.toLocaleString(language === "zh" ? "zh-CN" : "en", time);
}

function testAgeLabel(at, now = Date.now()) {
  const minutes = Math.floor((now - at) / 60_000);
  if (minutes < 1) return t("testJustNow");
  const format = TEST_AGE_FORMATS[language];
  if (minutes < 60) return format.format(-minutes, "minute");
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return format.format(-hours, "hour");
  return format.format(-Math.floor(hours / 24), "day");
}

function updateTestAgeLabels() {
  if (document.hidden) return;
  const now = Date.now();
  for (const label of $$(".node-test-time > span, #upstream-last-test time > span")) {
    const text = testAgeLabel(Date.parse(label.parentElement.dateTime), now);
    if (label.textContent !== text) label.textContent = text;
  }
}

function renderLastTest(entries, records) {
  let latest = null;
  for (const entry of entries) {
    const record = records.get(entry.id);
    if (record && (!latest || record.at > latest.at)) latest = record;
  }
  if (!latest) return "";
  const stale = testIsStale(latest);
  const title = t("lastTestTime", {time: testTime(latest, true)});
  const detail = stale ? `${title}\n${t("testConfigChanged")}` : title;
  return `<time class="node-test-time${stale ? " stale" : ""}" datetime="${new Date(latest.at).toISOString()}"${tooltipAttributes(detail, true)}>${icon("clock")}<span>${escapeHtml(testAgeLabel(latest.at))}</span></time>`;
}

function renderTest(entry, record, showPort, headingRegion) {
  if (!record) return "";
  const {result, error} = record;
  const port = showPort ? `<span class="test-exit-source">SOCKS5 ${escapeHtml(entry.socksPort)}</span>` : "";
  const stale = testIsStale(record);
  const exits = new Map();
  let checks = 0;
  for (const [key, name] of [["SOCKS", "SOCKS5"], ["HTTP", "HTTP"]]) {
    const item = result?.[key];
    if (!item) continue;
    checks++;
    if (item.ip) {
      if (!exits.has(item.ip)) exits.set(item.ip, []);
      exits.get(item.ip).push({name, item});
    }
  }
  const previous = stale ? `<span class="test-exit-source"${tooltipAttributes(t("testConfigChanged"), true)}>${t("previousTest")}</span>` : "";
  const geography = Array.from(exits, ([ip, probes]) => {
    const geo = result.locations?.[ip];
    const source = exits.size > 1 || probes.length < checks
      ? `<span class="test-exit-source">${probes.map(probe => probe.name).join(" / ")}</span>` : "";
    const locationName = geo?.location || (exits.size === 1 && result.location);
    const location = locationName
      ? escapeHtml(locationName)
      : `<span class="warn"${tooltipAttributes(geo?.error, true)}>${t("locationFailed")}</span>`;
    const tone = probes.every(probe => probe.item.ok) ? "good" : "bad";
    const region = exitRegion(locationName);
    const flag = region === headingRegion?.code && stale === headingRegion.stale ? "" : exitFlag(region);
    return `<div class="test-exit">${port}${source}${previous}<span class="test-exit-address ${tone}">${t("actualIp")} ${flag}<code>${escapeHtml(ip)}</code></span> · ${location}</div>`;
  }).join("");
  const failure = error ? errorText(error) : Object.values(result || {}).find(item => item?.error)?.error;
  return `<div class="node-test${stale ? " stale" : ""}">${geography ||
    `<div class="test-exit">${port}${previous}<span class="warn"${tooltipAttributes(failure, true)}>${t(error ? "testIncomplete" : "testNoExit")}</span></div>`}</div>`;
}

function testSearchTerms(record) {
  if (!record) return [];
  const {result, error} = record;
  const terms = [testTime(record), testTime(record, true)];
  if (testIsStale(record)) terms.push(t("previousTest"));
  if (error) return [...terms, t("testIncomplete"), errorText(error)];
  const probes = [result?.SOCKS, result?.HTTP].filter(Boolean);
  const hasExit = probes.some(probe => probe.ip);
  return [...terms, hasExit ? t("actualIp") : t("testNoExit"), result?.location,
    ...probes.flatMap(probe => [probe.ip, probeLabel(probe), probeLatency(probe), probe.error]),
    ...Object.values(result?.locations || {}).map(location => location?.location || t("locationFailed"))];
}

function renderNodeControls(node, entries) {
  const compact = {iconOnly: true};
  const busy = activeNodeTests.has(node.id);
  return `<div class="node-controls" role="group" aria-label="${escapeHtml(t("nodeActions"))}">
    ${entries.length ? button("node-test", node.id, busy ? "testing" : "test", {...compact, busy}) : ""}
    ${button("node-note", node.id, node.note ? "editNodeNote" : "addNodeNote", compact)}
    ${button("copy-node", node.id, "copyNode", compact)}
    ${button("node-edit", node.id, "editNodeAction", compact)}
    ${button("node-delete", node.id, "deleteNodeAction", {iconOnly: true, danger: true})}
  </div>`;
}

function nodeHeading(address, node, entries, records, number, region, sortable) {
  const badge = sortable
    ? `<button type="button" class="node-number" data-node-order draggable="true" aria-controls="node-order-actions" aria-expanded="false" aria-label="${escapeHtml(t("nodeOrderLabel", {address, number}))}"${tooltipAttributes(t("nodeOrderHint"))}>${icon("grip")}${number}</button>`
    : number ? `<span class="node-number">${number}</span>` : "";
  const locale = language === "zh" ? "zh-CN" : "en";
  const regionLabel = region ? t("observedExitRegion", {
    region: new Intl.DisplayNames([locale], {type: "region"}).of(region.code),
  }) : "";
  const flag = region ? exitFlag(region.code, region.stale ? `${t("previousTest")} · ${regionLabel}` : regionLabel) : "";
  const status = !node ? "" : activeNodeTests.has(node.id)
    ? `<span class="node-test-pending" role="status">${t("testing")}</span>`
    : renderLastTest(entries, records);
  return `<div class="node-heading"><div class="node-heading-main">${badge}<div class="node-address-line">${flag}<span class="${number ? "address" : "node-variant-address"}"${tooltipAttributes(address, true)}>${escapeHtml(address)}</span>${node ? renderNodeControls(node, entries) : ""}</div></div>${status}</div>`;
}

function linkifyNodeNote(note) {
  const host = String.raw`(?:localhost|(?:[a-z0-9-]+\.)+[a-z][a-z0-9-]+|(?:\d{1,3}\.){3}\d{1,3}|\[[0-9a-f:.]+\])`;
  const tail = String.raw`[^\s<>"'，。；：！？、）】》]`;
  const addresses = new RegExp(String.raw`(?<![\w@./\\:-])(?:[a-z][a-z0-9+.-]*://${tail}+|${host}(?::\d+)?(?:[/?#]${tail}*)?(?![\w@:-]|\.[\w.]))`, "gi");
  let html = "";
  let end = 0;
  for (const match of note.matchAll(addresses)) {
    const address = match[0].replace(/[.,;!?]+$/, "").replace(/\)+$/, suffix => {
      const opened = match[0].split("(").length - 1;
      const closed = match[0].split(")").length - 1;
      return suffix.slice(0, Math.max(0, suffix.length - Math.max(0, closed - opened)));
    });
    const withScheme = /^[a-z][a-z0-9+.-]*:\/\//i.test(address);
    const localAddress = /^(?:(?:localhost|(?:\d{1,3}\.){3}\d{1,3})(?=[:/?#]|$)|\[)/i.test(address);
    let url;
    try {
      url = new URL(withScheme ? address : `http${localAddress ? "" : "s"}://${address}`);
    } catch {
      continue;
    }
    if (!["http:", "https:"].includes(url.protocol) || url.username || url.password) continue;
    html += escapeHtml(note.slice(end, match.index));
    html += `<a class="node-note-link" href="${escapeHtml(url.href)}" target="_blank" rel="noopener noreferrer">${escapeHtml(address)}</a>`;
    end = match.index + address.length;
  }
  return html + escapeHtml(note.slice(end));
}

function renderNodeNote(node) {
  return node.note ? `<div class="node-note">${linkifyNodeNote(node.note)}</div>` : "";
}

function entryTestStatus(entry, record) {
  if (!record) return "untested";
  if (testIsStale(record)) return "stale";
  if (record.error) return "incomplete";
  const probes = [record.result?.SOCKS];
  if (entry.httpPort) probes.push(record.result?.HTTP);
  if (probes.some(probe => probe?.ok === false)) return "failed";
  return probes.every(probe => probe?.ok === true) ? "passed" : "incomplete";
}

function nodeOrderKey() {
  return `proxy-manager-node-order:${state.configPath}`;
}

function orderedNodeVariants() {
  const groups = new Map();
  const hosts = new Map();
  for (const node of state.nodes) {
    const key = node.addressKey || node.host;
    hosts.set(node.id, key);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push({node, entries: state.entries.filter(entry => entry.nodeId === node.id)});
  }
  const saved = nodeDisplay?.order ?? (!nodeMigration && legacyNodeOrder());
  if (!Array.isArray(saved)) return groups;
  const preferred = new Set(saved.filter(id => hosts.has(id)).map(id => hosts.get(id)));
  const order = [...groups.keys()].filter(host => !preferred.has(host)).concat([...preferred]);
  return new Map(order.map(host => [host, groups.get(host)]));
}

function nodeGroups() {
  const groups = orderedNodeVariants();
  const pairs = nodeScriptPairs();
  return Array.from(groups, ([host, variants], index) => {
    const entries = variants.flatMap(({entries}) => entries);
    const records = new Map(entries.map(entry => [entry.id, readTestResult(entry.id)]));
    const entryStatuses = new Map(entries.map(entry => [entry.id, entryTestStatus(entry, records.get(entry.id))]));
    const statuses = [...entryStatuses.values()];
    const status = ["failed", "incomplete", "stale", "untested"].find(value => statuses.includes(value)) ||
      (entries.length ? "passed" : "untested");
    const regions = new Set([...records.values()].flatMap(record => [
      record?.result?.location, ...Object.values(record?.result?.locations || {}).map(item => item?.location),
    ]).map(exitRegion).filter(Boolean));
    return {host, variants, number: groups.size - index, entries, pairs, records, entryStatuses, status, regions};
  });
}

function matchingNodeGroups(groups, query) {
  const words = query ? query.split(/\s+/) : [];
  return groups.filter(({host, variants, pairs, records, status, regions}) => {
    if (nodeFilters.region && !regions.has(nodeFilters.region)) return false;
    if (nodeFilters.status && status !== nodeFilters.status) return false;
    if (!words.length) return true;
    const searchable = variants.flatMap(({node, entries}) => {
      const terms = [nodeAddress(node), host, node.username, node.id, node.note];
      for (const entry of entries) {
        const bind = entry.localHost || "127.0.0.1";
        terms.push(hostPort(bind, entry.socksPort), "SOCKS5");
        for (const {path, environment} of pairs.get(entry.id)) {
          terms.push(path);
          if (environment) terms.push(environmentName(environment), environmentDirectory(environment));
        }
        if (entry.httpPort) terms.push(hostPort(bind, entry.httpPort), "HTTP");
        terms.push(...testSearchTerms(records.get(entry.id)));
      }
      return terms;
    });
    const text = searchable.join(" ").toLowerCase();
    return words.every(word => text.includes(word));
  });
}

function failedRetestJobs(groups) {
  return groups.filter(group => group.status === "failed").map(group => group.variants
    .filter(({node, entries}) => !activeNodeTests.has(node.id) &&
      entries.some(entry => group.entryStatuses.get(entry.id) === "failed"))
    .map(({node}) => node.id)).filter(ids => ids.length);
}

function renderRetestButton(count) {
  const control = $("#retry-failed");
  const label = retestBatch ? t("retestProgress", {count: retestBatch.processed, total: retestBatch.total}) :
    count ? t("retryFailedCount", {count}) : t("retryFailed");
  setLabel(control, label);
  control.disabled = !!retestBatch || !count || !state.nodeDetails;
  control.dataset.tooltip = t("retryFailedScope");
  const announcement = $("#retest-announcement");
  const text = retestBatch ? label : "";
  if (announcement.textContent !== text) announcement.textContent = text;
}

function renderNodeFilters(groups, visible) {
  const regionSelect = $("#node-region-filter");
  const regions = new Set(groups.flatMap(group => [...group.regions]));
  if (nodeFilters.region) regions.add(nodeFilters.region);
  const locale = language === "zh" ? "zh-CN" : "en";
  const displayNames = new Intl.DisplayNames([locale], {type: "region"});
  const options = [...regions].map(code => [displayNames.of(code), code]).sort(([a], [b]) => a.localeCompare(b, locale));
  options.unshift([t("allRegions"), ""]);
  if (options.length !== regionSelect.options.length ||
      options.some(([label, value], index) => regionSelect.options[index].value !== value || regionSelect.options[index].text !== label)) {
    const richOptions = supportsOptionGraphics(regionSelect);
    const choices = options.map(([label, value]) => {
      const option = new Option(label, value);
      if (richOptions) {
        setOptionGraphic(option, exitFlag(value));
        if (value) positionExitFlag(option.firstElementChild);
      }
      return option;
    });
    Array.from(regionSelect.options).forEach(option => option.remove());
    regionSelect.append(...choices);
  }
  regionSelect.value = nodeFilters.region;
  regionSelect.setAttribute("aria-label", t("testRegionFilter"));
  $("#node-test-filter").setAttribute("aria-label", t("testStatusFilter"));
  renderRetestButton(failedRetestJobs(visible).length);
}

function nodeRows(groups) {
  return groups.map(({host, variants, number, entries, pairs, records}) => {
    const rows = variants.flatMap(({node, entries}) => {
      if (!entries.length) return [{node, entry: null, allocation: "pair"}];
      const hasTerminal = entries.some(entry => entry.kind === "terminal");
      const canReuse = entries.some(canReuseSocks);
      return entries.map((entry, index) => ({
        node, entry, allocation: hasTerminal ? "" : canReuseSocks(entry) ? "http" : !canReuse && index === 0 ? "pair" : "",
      }));
    });
    const rowCount = rows.reduce((total, {entry}) => total + (pairs.get(entry?.id)?.length || 1), 0);
    const oneNode = variants.length === 1 ? variants[0].node : null;
    const region = headingExitRegion(records);
    const results = list => `<div aria-live="polite" class="node-tests">${list.map(entry =>
      renderTest(entry, records.get(entry.id), list.length > 1, region)).join("")}</div>`;
    const identity = `<th class="node-identity" rowspan="${rowCount}" scope="rowgroup">
      ${nodeHeading(host, oneNode, entries, records, String(number).padStart(2, "0"), region, groups.length > 1)}
      ${oneNode ? results(entries) + renderNodeNote(oneNode) : variants.map(({node, entries}) => `<div class="node-variant">
        ${nodeHeading(nodeAddress(node), node, entries, records)}
        ${results(entries)}
        ${renderNodeNote(node)}
      </div>`).join("")}
    </th>`;
    return `<tbody class="node-group" data-node-host="${escapeHtml(host)}">${rows.map(({node, entry, allocation}, i) =>
      renderEntryRows(node, entry, variants.length, pairs.get(entry?.id) || [], allocation, records.get(entry?.id), i === 0 ? identity : "")).join("")}</tbody>`;
  });
}

function renderTable() {
  if (tab === "wtHistory") return;
  hideTooltip();
  scriptWindows.hide();
  const orderActions = $("#node-order-actions");
  if (orderActions.matches(":popover-open")) orderActions.hidePopover();
  const query = $("#search").value.trim().toLowerCase();
  let headers, rows;
  if (tab === "nodes") {
    headers = ["remoteNode", "localAddressColumn", "linkedAgentEnvironments", "agentLauncherColumn"];
    const groups = nodeGroups();
    const visible = matchingNodeGroups(groups, query);
    renderNodeFilters(groups, visible);
    rows = nodeRows(visible);
  } else if (tab === "agentEnvironments") {
    headers = ["agentEnvironment", "environmentDirectory", "environmentScripts", "actions"];
    rows = environmentRows(query);
  } else {
    const backups = state.backups.filter(b => `${b.id} ${b.label}`.includes(query));
    headers = ["backupTime", "backupAction", "backupId", "actions"];
    rows = backups.map(backup => `<tr><td>${escapeHtml(backup.created.split(".")[0].replace("T", " "))}</td><td>${t(`operation.${backup.label}`)}</td><td class="script-name">${escapeHtml(backup.id)}</td><td><div class="actions">${button("restore", backup.id, "restore")}</div></td></tr>`);
  }
  $("#result-count").textContent = t("resultCount", {count: rows.length});
  const groups = tab === "nodes";
  const body = groups ? rows.join("") : `<tbody>${rows.join("")}</tbody>`;
  const empty = tab === "agentEnvironments" && !state.agentEnvironments ? "agentEnvironmentRestart" :
    groups && (query || nodeFilters.region || nodeFilters.status) ? "nodeNoMatches" : "empty";
  const table = $("#table-container");
  table.innerHTML = rows.length ? `<table class="${groups ? "node-table" : tab === "agentEnvironments" ? "environment-table" : ""}"><thead><tr>${headers.map(h => `<th scope="col">${t(h)}</th>`).join("")}</tr></thead>${body}</table>` : `<div class="empty">${t(empty)}</div>`;
  $$(".test-exit-flag", table).forEach(positionExitFlag);
  scriptWindows.syncControls();
}

function initNodeOrdering() {
  const table = $("#table-container");
  const actions = $("#node-order-actions");
  const up = $("[data-node-move=up]", actions);
  const down = $("[data-node-move=down]", actions);
  const rows = () => $$(".node-group", table);
  let source = null;
  let insertion = null;
  let opener = null;

  async function move(row, target, after, focus) {
    if (savingNodeOrder) return;
    const visible = rows().map(group => group.dataset.nodeHost);
    const host = row.dataset.nodeHost;
    const destination = target.dataset.nodeHost;
    const index = visible.indexOf(host);
    if (index === -1 || !visible.includes(destination) || host === destination) return;
    visible.splice(index, 1);
    const nextIndex = visible.indexOf(destination) + Number(after);
    if (nextIndex === index) return;
    visible.splice(nextIndex, 0, host);

    // Reorder only the visible slots so a filtered move keeps hidden nodes in place.
    const groups = orderedNodeVariants();
    const visibleHosts = new Set(visible);
    const pending = visible.values();
    const order = [...groups.keys()].map(key => visibleHosts.has(key) ? pending.next().value : key);
    savingNodeOrder = true;
    try {
      const ids = order.flatMap(key => groups.get(key).map(({node}) => node.id));
      const {display, conflict} = await request("node-display", {
        operation: "order", order: ids, orderVersion: nodeDisplay?.orderVersion ?? 0,
      });
      acceptNodeDisplay(display);
      if (conflict) {
        refreshNodeTests();
        toast(t("nodeOrderConflict"), true);
        return;
      }
    } catch (error) {
      toast(`${t("nodeOrderStorageUnavailable")} ${errorText(error)}`, true);
      return;
    } finally {
      savingNodeOrder = false;
    }
    if (tab !== "nodes") return;
    renderTable();
    const moved = rows().find(group => group.dataset.nodeHost === host);
    if (focus && moved) $("[data-node-order]", moved)?.focus();
    $("#node-order-announcement").textContent = t("nodeOrderMoved", {address: host, number: order.length - order.indexOf(host)});
  }

  function clearInsertion() {
    insertion?.classList.remove("drop-before", "drop-after");
    insertion = null;
  }

  function endDrag() {
    clearInsertion();
    source?.classList.remove("is-dragging");
    source = null;
  }

  const isAfter = (event, row) => {
    const bounds = row.getBoundingClientRect();
    return event.clientY > bounds.top + bounds.height / 2;
  };

  table.addEventListener("dragstart", event => {
    const handle = event.target.closest("[data-node-order]");
    if (!handle) return;
    endDrag();
    hideTooltip();
    if (actions.matches(":popover-open")) actions.hidePopover();
    source = handle.closest(".node-group");
    source.classList.add("is-dragging");
    handle.addEventListener("dragend", endDrag, {once: true});
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("application/x-proxy-manager-node", source.dataset.nodeHost);
  });
  table.addEventListener("dragover", event => {
    if (!source?.isConnected) return;
    const target = event.target.closest(".node-group");
    clearInsertion();
    if (!target || target === source) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "move";
    insertion = target;
    target.classList.add(isAfter(event, target) ? "drop-after" : "drop-before");
  });
  table.addEventListener("dragleave", event => {
    if (!table.contains(event.relatedTarget)) clearInsertion();
  });
  table.addEventListener("drop", event => {
    if (!source?.isConnected) return;
    const target = event.target.closest(".node-group");
    if (!target || target === source) return;
    event.preventDefault();
    const row = source;
    endDrag();
    move(row, target, isAfter(event, target), false);
  });

  table.addEventListener("click", event => {
    const handle = event.target.closest("[data-node-order]");
    if (!handle) return;
    const list = rows();
    const index = list.indexOf(handle.closest(".node-group"));
    up.disabled = index === 0;
    down.disabled = index === list.length - 1;
    hideTooltip();
    opener?.setAttribute("aria-expanded", "false");
    opener = handle;
    opener.setAttribute("aria-expanded", "true");
    actions.setAttribute("aria-label", t("nodeOrder"));
    if (!actions.matches(":popover-open")) actions.showPopover();
    const bounds = handle.getBoundingClientRect();
    actions.style.left = `${Math.max(4, Math.min(bounds.left, document.documentElement.clientWidth - actions.offsetWidth - 4))}px`;
    actions.style.top = `${bounds.bottom + actions.offsetHeight + 8 < window.innerHeight ? bounds.bottom + 4 : bounds.top - actions.offsetHeight - 4}px`;
    (up.disabled ? down : up).focus();
  });
  actions.addEventListener("toggle", event => {
    if (event.newState === "closed") opener?.setAttribute("aria-expanded", "false");
  });
  for (const control of [up, down]) {
    control.addEventListener("click", () => {
      const row = opener?.closest(".node-group");
      const list = rows();
      const after = control === down;
      const target = list[list.indexOf(row) + (after ? 1 : -1)];
      actions.hidePopover();
      if (row?.isConnected && target) move(row, target, after, true);
    });
  }
}

function refreshNodeTests() {
  if (tab !== "nodes") return;
  const table = $("#table-container");
  const focused = document.activeElement;
  const action = table.contains(focused) ? focused.dataset.action : "";
  renderTable();
  if (action) {
    $$("button[data-action]", table).find(button =>
      button.dataset.action === action && button.dataset.id === focused.dataset.id)?.focus({preventScroll: true});
  }
}

function environmentName(environment) {
  return environment.name || t("windowsAgentEnvironment");
}

function environmentDirectory(environment) {
  return environment.directory || environment.home || "%USERPROFILE%\\.gemini\\antigravity-cli";
}

function agentLogo(agent) {
  const product = AGENT_LOGOS[agent];
  return product ? `<img class="environment-logo" alt="" src="/static/img/${product}.png">` : "";
}

function environmentLink(environment) {
  const name = environmentName(environment);
  const exists = environment.directoryExists ?? (environment.home && environment.available);
  const logo = agentLogo(environment.agent);
  if (!exists) return `<span class="environment-name">${logo}<span>${escapeHtml(name)}</span></span>`;
  const label = escapeHtml(t("openEnvironmentFolderNamed", {name}));
  return `<button type="button" class="record-link environment-name" data-action="env-open" data-id="${escapeHtml(environment.id)}"
    aria-label="${label}"${tooltipAttributes(environmentDirectory(environment))}>${logo || icon("folder")}<span>${escapeHtml(name)}</span></button>`;
}

function scriptAbsolutePath(path) {
  const directory = state.configPath.replace(/[^\\/]+$/, "");
  return /^[a-z]:[\\/]|^[\\/]/i.test(path) ? path : directory + path.replace(/[\\/]/g, directory.at(-1));
}

function scriptRecord(path, {missing = false, stem, agent, removable = false} = {}) {
  const name = path.split(/[\\/]/).at(-1);
  const params = {name};
  const displayName = stem && name.toLowerCase().startsWith(`${stem.toLowerCase()}-`)
    ? `<span class="script-stem">${escapeHtml(name.slice(0, stem.length))}</span><span class="script-suffix">${escapeHtml(name.slice(stem.length))}</span>`
    : escapeHtml(name);
  const terminal = applicationIcon(state.scriptAppIcons?.terminal) || icon("terminal");
  const tracked = state.agentWindows && !missing;
  const count = tracked ? scriptWindows.count(path) : 0;
  const badge = tracked ? `<button type="button" class="script-window-count" aria-label="${escapeHtml(t("showScriptWindows", {count}))}" aria-expanded="false" aria-pressed="false"${count ? "" : " hidden"}>${count || ""}</button>` : "";
  return `<div class="script-record">
    <div class="script-launch">
    <button type="button" class="record-link script-link" data-action="script-run" data-id="${escapeHtml(path)}"
      aria-label="${escapeHtml(scriptRunLabel(path, count))}"${tooltipAttributes(scriptAbsolutePath(path))}${tracked ? ` data-terminal-script data-agent="${escapeHtml(agent)}" aria-expanded="false"` : ""}${missing ? " disabled" : ""}><span class="script-icon" aria-hidden="true">${terminal}${agentLogo(agent)}</span><span class="script-filename">${displayName}</span></button>${badge}
    </div>
    <span class="script-controls">
      ${button("script-edit", path, "editScriptNamed", {iconOnly: true, params, disabled: missing, image: state.scriptEditorIcon})}
      ${button("script-folder", path, "openScriptFolderNamed", {iconOnly: true, params})}
      ${removable ? button("script-delete", path, "deleteScriptNamed", {iconOnly: true, danger: true, params}) : ""}
    </span>
  </div>`;
}

function environmentScriptCounts(scripts) {
  const addresses = new Set(scripts.map(item => item.target.host).filter(Boolean));
  const ips = [...addresses].filter(address => address.includes(":") || /^\d+(?:\.\d+){3}$/.test(address)).length;
  const domains = addresses.size - ips;
  const parts = [];
  if (ips) parts.push(t(ips === 1 ? "environmentIpOne" : "environmentIpCount", {count: ips}));
  if (domains) parts.push(t(domains === 1 ? "environmentDomainOne" : "environmentDomainCount", {count: domains}));
  parts.push(t(scripts.length === 1 ? "environmentBatOne" : "environmentBatCount", {count: scripts.length}));
  return parts.join(" · ");
}

function environmentRows(query) {
  return (state.agentEnvironments || []).filter(environment => {
    const terms = [environmentName(environment), AGENT_NAMES[environment.agent], environmentDirectory(environment), environment.note];
    for (const script of environment.scripts) terms.push(script.target.host, script.file);
    return terms.join(" ").toLowerCase().includes(query);
  }).map(environment => {
    const {id, agent, home, available, scripts, note} = environment;
    const directoryExists = environment.directoryExists ?? (home ? available : null);
    const counts = environmentScriptCounts(scripts);
    const generate = available ? button("env-generate", id, "environmentGenerateBat") : "";
    const remove = home ? button("env-remove", id, "removeEnvironmentRecord", {danger: true}) : "";
    const noteAction = state.agentEnvironmentNotes ? button("env-note", id, note ? "editNodeNote" : "addNodeNote", {iconOnly: true}) : "";
    return `<tr class="environment-row">
      <td><div class="environment-heading">${environmentLink(environment)}${noteAction}</div><small>${AGENT_NAMES[agent]}</small>${note ? `<div class="environment-note">${escapeHtml(note)}</div>` : ""}</td>
      <td><span class="script-name">${escapeHtml(environmentDirectory(environment))}</span>${directoryExists === false ? `<small class="warn">${t("environmentFolderMissing")}</small>` : ""}</td>
      <td><span>${counts}</span></td>
      <td><div class="row-actions environment-actions">
        ${generate}${button("env-scripts", id, "viewEnvironmentScripts")}
        ${button("env-edit", id, "renameEnvironment")}${remove}
      </div></td>
    </tr>`;
  });
}

async function previewEnvironmentPath() {
  const sequence = ++environmentPathPreview;
  const {agent, parent, expectedHome} = $("#environment-form").elements;
  const submit = $("#environment-submit");
  const preview = $("#environment-directory-preview");
  const error = $("#environment-error");
  $("#environment-parent-display").textContent = parent.value;
  $("#environment-home-hint").textContent = t(agent.value === "antigravity-acp" ? "antigravityAcpHint" : `${agent.value}HomeHint`);
  preview.textContent = t("loading");
  error.textContent = "";
  expectedHome.value = "";
  submit.disabled = true;
  try {
    const result = await request("agent-environment", {operation: "preview-create", agent: agent.value, parent: parent.value});
    if (sequence !== environmentPathPreview) return;
    expectedHome.value = result.home;
    preview.textContent = result.home;
    submit.disabled = false;
  } catch (failure) {
    if (sequence !== environmentPathPreview) return;
    preview.textContent = "";
    error.textContent = errorText(failure);
  }
}

function openEnvironment(environment) {
  const form = $("#environment-form");
  form.reset();
  form.elements.id.value = environment?.id || "";
  form.elements.parent.value = state.profileBase;
  form.elements.agent.disabled = !!environment;
  form.elements.name.disabled = !environment;
  $("#environment-profile-fields").classList.toggle("hidden", !!environment);
  $("#environment-rename-field").classList.toggle("hidden", !environment);
  $("#environment-fixed-home").classList.toggle("hidden", !environment);
  $("#environment-fixed-home").textContent = environment ? environmentDirectory(environment) : "";
  $("#environment-title").textContent = t(environment ? "renameEnvironment" : "newAgentEnvironment");
  $("#environment-error").textContent = "";
  setLabel($("#environment-submit"), t(environment ? "save" : "createEnvironment"));
  ++environmentPathPreview;
  if (environment) {
    form.elements.name.value = environment.name;
    $("#environment-submit").disabled = false;
  }
  $("#environment-dialog").showModal();
  if (!environment) previewEnvironmentPath();
}

function openEnvironmentRegistration() {
  const form = $("#environment-register-form");
  form.reset();
  $("#register-selection").classList.add("hidden");
  $("#register-detected").classList.add("hidden");
  $("#register-environment-error").textContent = "";
  $('button[type="submit"]', form).disabled = true;
  $("#environment-register-dialog").showModal();
}

async function selectEnvironmentSource(mode) {
  const form = $("#environment-register-form");
  const controls = form.elements;
  try {
    await withBusy(async () => {
      const selection = await request("agent-environment", {operation: "pick-folder", mode, language});
      if (!selection.path) return;
      controls.path.value = selection.path;
      controls.source.value = mode === "bat" ? "bat" : "directory";
      controls.expectedAgent.value = controls.expectedHome.value = "";
      $("#register-source-display").textContent = selection.path;
      $("#register-selection").classList.remove("hidden");
      $("#register-detected").classList.add("hidden");
      $("#register-environment-error").textContent = "";
      $('button[type="submit"]', form).disabled = true;
      const result = await request("agent-environment", {operation: "inspect", source: controls.source.value, path: selection.path});
      controls.expectedAgent.value = result.agent;
      controls.expectedHome.value = result.home;
      $("#register-agent-display").textContent = `${AGENT_PROVIDERS[result.agent]} · ${AGENT_NAMES[result.agent]}`;
      $("#register-home-display").textContent = result.home;
      $("#register-detected").classList.remove("hidden");
      $('button[type="submit"]', form).disabled = false;
    });
  } catch (error) { $("#register-environment-error").textContent = errorText(error); }
}

function targetAddress(target) {
  const socks = hostPort(target.localHost, target.socksPort);
  const http = hostPort(target.localHost, target.httpPort);
  return `SOCKS5 ${socks} · HTTP ${http}`;
}

function environmentTarget(element, environment) {
  element.textContent = `${environmentName(environment)} · ${environmentDirectory(environment)}`;
}

function openEnvironmentScripts(environment) {
  environmentTarget($("#environment-scripts-target"), environment);
  $("#environment-open-scripts").classList.toggle("hidden", !environment.scripts.some(script => script.file.startsWith("startWtByProxyBat/")));
  $("#environment-script-list").innerHTML = environment.scripts.length ? environment.scripts.map(script => `
    <article class="environment-script">
      <div class="environment-script-head"><strong class="address">${escapeHtml(script.target.host || t("agentUnknownTarget"))}</strong>
      <span class="${script.status === "ready" ? "good" : "warn"}">${t(`environmentScript.${script.status}`)}</span></div>
      <code>${escapeHtml(targetAddress(script.target))}</code>
      <div class="script-name">${scriptRecord(script.file, {agent: environment.agent, missing: script.status === "fileMissing"})}</div>
    </article>`).join("") : `<p class="form-note">${t("noEnvironmentScripts")}</p>`;
  $("#environment-scripts-dialog").showModal();
}

function openEnvironmentGenerate(environment) {
  const form = $("#environment-generate-form");
  form.reset();
  form.elements.id.value = environment.id;
  environmentTarget($("#environment-generate-target"), environment);
  const linked = new Set(environment.scripts.filter(script => script.status === "ready").map(script => script.entryId));
  const entries = state.entries.filter(entry => entry.kind === "terminal");
  $("#environment-target-list").innerHTML = entries.length ? entries.map(entry => {
    const node = state.nodes.find(item => item.id === entry.nodeId);
    return `<label class="environment-target-option"><input type="checkbox" name="entryIds" value="${escapeHtml(entry.id)}">
      <span><strong class="address">${escapeHtml(node.host)}</strong>${linked.has(entry.id) ? ` <small class="good">${t("environmentHasScript")}</small>` : ""}
      <code>${escapeHtml(targetAddress(entry))}</code>${node.note ? `<small>${linkifyNodeNote(node.note)}</small>` : ""}</span></label>`;
  }).join("") : `<p class="form-note">${t("noTerminalTargets")}</p>`;
  updateEnvironmentPreview();
  $("#environment-generate-dialog").showModal();
}

function environmentGenerationPayload(form, operation) {
  const data = new FormData(form);
  return {operation, id: data.get("id"), entryIds: data.getAll("entryIds")};
}

async function updateEnvironmentPreview() {
  const current = ++environmentPreview;
  const form = $("#environment-generate-form");
  const submit = $('button[type="submit"]', form);
  const payload = environmentGenerationPayload(form, "preview");
  const preview = $("#environment-preview");
  preview.replaceChildren();
  $("#environment-generate-error").textContent = "";
  submit.disabled = true;
  if (!payload.entryIds.length) return;
  preview.textContent = t("loading");
  try {
    const result = await request("agent-environment", payload);
    if (current !== environmentPreview) return;
    preview.innerHTML = `<p class="form-note">${t("agentScriptPreview")}</p><ul class="launcher-files">${result.files.map(file =>
      `<li class="script-name">${icon("file")}<span>${escapeHtml(file.filename)}</span></li>`).join("")}</ul>`;
    submit.disabled = false;
  } catch (error) {
    if (current !== environmentPreview) return;
    preview.replaceChildren();
    $("#environment-generate-error").textContent = errorText(error);
  }
}

function showField(selector, visible) {
  const field = $(selector);
  field.classList.toggle("hidden", !visible);
  $("input, select", field).disabled = !visible;
}

async function openNode(id) {
  if (!state.nodeWorkspace) { toast(t("nodeManagerRestart"), true); return; }
  const node = id && state.nodes.find(item => item.id === id);
  const credentials = node ? await request("node-credentials", {id}) : {};
  const form = $("#node-form");
  form.reset();
  $("#node-line").value = "";
  $("#node-error").textContent = "";
  $("#import-section").classList.toggle("hidden", !!id);
  $("#node-create-hint").classList.toggle("hidden", !!id);
  form.elements.id.value = id || "";
  if (node) {
    for (const key of ["host", "port", "note"]) form.elements[key].value = node[key] ?? "";
    form.elements.username.value = credentials.username ?? "";
    form.elements.proxyCredential.value = credentials.password ?? "";
  }
  $("#node-dialog-title").textContent = t(id ? "editNode" : "addNode");
  $("#node-dialog").showModal();
}

function openEntry(id, protocol) {
  if (!state.nodeWorkspace) { toast(t("nodeManagerRestart"), true); return; }
  const entry = state.entries.find(item => item.id === id);
  const node = state.nodes.find(item => item.id === entry?.nodeId);
  if (!node) { toast(t("error.not_found"), true); return; }
  const form = $("#entry-form");
  form.reset();
  form.elements.nodeId.value = node.id;
  $("#entry-target-address").textContent = node.host;
  const variant = $("#entry-target-variant");
  variant.textContent = t("entryTargetVariant", {port: node.port, id: node.id});
  variant.classList.toggle("hidden", !state.nodes.some(item => item.id !== node.id && item.addressKey === node.addressKey));
  $("#entry-error").textContent = "";
  form.elements.id.value = id;
  form.elements.socksPort.value = entry.socksPort;
  form.elements.httpPort.value = entry.httpPort ?? "";
  showField("#entry-socks-field", protocol === "socks");
  showField("#entry-http-field", protocol === "http");
  $("#entry-script-hint").classList.toggle("hidden", !Object.keys(entry.agentScripts || {}).length);
  const remove = $("#entry-delete");
  remove.classList.toggle("hidden", node.entries.length < 2);
  remove.dataset.id = id;
  $("#entry-dialog-title").textContent = t("editLocalPort", {protocol: protocolName(protocol)});
  $("#entry-dialog").showModal();
  form.elements[`${protocol}Port`].focus();
}

function openAction(title, description, handler, danger = false, confirmLabel = "confirm") {
  $("#action-title").textContent = title;
  $("#action-description").textContent = description;
  $("#action-detail").replaceChildren();
  $("#action-confirm").className = danger ? "danger" : "primary";
  $("#action-confirm").classList.toggle("hidden", !handler);
  $("#action-confirm").dataset.icon = danger ? "trash" : "check";
  setLabel($("#action-confirm"), t(confirmLabel));
  setLabel($("#action-cancel"), t(handler ? "cancel" : "close"));
  actionHandler = handler;
  $("#action-dialog").showModal();
}

function renderTerminalPolicy() {
  const control = $("#terminal-policy");
  const needsRepair = !!terminalPolicy?.confirmation;
  control.classList.toggle("policy-warning", needsRepair || !!terminalPolicy?.blocked);
  setLabel(control, t(needsRepair ? "terminalPolicyRepairAvailable" :
    terminalPolicy?.blocked ? "terminalPolicyBlocked" : "repairTerminalPolicy"));
}

async function refreshTerminalPolicy() {
  terminalPolicy = await request("terminal-script-policy", {});
  renderTerminalPolicy();
  return terminalPolicy;
}

async function openTerminalPolicyRepair() {
  const status = await withBusy(refreshTerminalPolicy);
  const lines = [t("terminalPolicyPurpose"), t("terminalPolicyStatus", status)];
  if (status.groupManaged && status.blocked) lines.push(t("terminalPolicyManaged"));
  else if (status.policy === "AllSigned") lines.push(t("terminalPolicyNeedsSignature"));
  else if (!status.confirmation) lines.push(t("terminalPolicyNoChanges"));
  if (status.changePolicy) lines.push(t("terminalPolicyChange"));
  if (status.unblock.length) {
    lines.push(t("terminalPolicyUnblock", {files: status.unblock.join(", ")}));
  }
  const repair = status.confirmation ? async () => {
    await request("terminal-script-policy", {confirm: status.confirmation});
    const verified = await refreshTerminalPolicy();
    if (verified.blocked) throw Object.assign(new Error(), {code: "terminal_policy_repair_incomplete"});
    toast(t("terminalPolicyRepaired"));
  } : null;
  openAction(t(status.confirmation ? "terminalPolicyRepairAvailable" : "repairTerminalPolicy"),
    lines.join("\n\n"), repair, false, "confirmTerminalPolicyRepair");
}

function browserAssociations(associations, compact = false) {
  const { http, https } = associations;
  if (compact && http.id && http.id.toLowerCase() === https.id.toLowerCase() && http.name === https.name) {
    return `HTTP / HTTPS · ${http.name || t("browserUnknown")}`;
  }
  return ["http", "https"].map(protocol =>
    `${protocol.toUpperCase()} · ${associations[protocol].name || t("browserUnknown")}`).join("  |  ");
}

function browserDefaultAction(status) {
  if (!status?.current.http.id || !status.current.https.id) return "";
  return status.active.length ? "restore" : "enable";
}

function renderBrowserStatus() {
  const status = browserStatus;
  const active = status?.active.length ?? 0;
  const operation = browserDefaultAction(status);
  const summary = !operation ? (active ? "browserActiveUnconfirmed" : "browserStatusUnknown") :
    active === 2 ? "browserActive" : active ? "browserPartlyActive" :
    status.restored ? "browserMatchesPrevious" : "browserInactive";
  $(".browser-tools").dataset.browserState = active === 2 ? "active" : active ? "partial" : "inactive";
  const marks = new Map();
  if (status) {
    for (const protocol of ["http", "https"]) {
      const identity = status.current[protocol].id.toLowerCase();
      const graphic = status.active.includes(protocol) ? `<span class="browser-mark-block">${icon("block")}</span>`
        : applicationIcon(status.icons?.[protocol]);
      if (graphic || !marks.has(identity)) marks.set(identity, graphic || icon("globe"));
    }
  }
  $("#browser-marks").innerHTML = [...marks.values()].join("") || icon("globe");
  const badge = $("#browser-state");
  badge.textContent = t(summary);
  badge.classList.remove("hidden");
  const toggle = $("#browser-toggle");
  const restore = active > 0;
  toggle.disabled = !operation;
  toggle.dataset.icon = restore ? "restore" : "block";
  setLabel(toggle, t(restore ? "browserRestore" : "browserEnable"));
  $("#browser-status").textContent = status ? browserAssociations(status.current, true) : t("browserStatusUnavailable");
}

async function refreshBrowserStatus() {
  try { browserStatus = await request("null-browser", {operation: "status"}); }
  catch { browserStatus = null; }
  renderBrowserStatus();
}

async function toggleBrowserDefault() {
  const operation = browserDefaultAction(browserStatus);
  if (!operation) return;
  await withBusy(refreshBrowserStatus);
  if (operation !== browserDefaultAction(browserStatus)) {
    toast(t("browserStateChanged"));
    return;
  }
  return handleBrowserAction(operation);
}

async function handleBrowserAction(operation) {
  if (operation === "clear-log") {
    openAction(t("browserClearLog"), t("browserClearLogConfirm"), async () => {
      await request("null-browser", {operation});
      toast(t("browserLogCleared"));
    }, true);
    return;
  }
  const status = await withBusy(() => request("null-browser", {operation}));
  if (operation === "open-log") return;
  browserStatus = status;
  renderBrowserStatus();
  if (operation === "enable") {
    const guidance = [t("browserEnableGuide"), t("browserLogPrivacy")];
    openAction(t("browserEnable"), guidance.join("\n\n"), null);
  } else if (operation === "restore") {
    if (status.restored) {
      toast(t("browserMatchesPrevious"));
      return;
    }
    const lines = [status.saved ? t("browserRestoreGuide", {previous: browserAssociations(status.saved)}) :
      t("browserRestoreManual")];
    if (status.missing?.length) lines.push(t("browserRestoreMissing", {protocols: status.missing.join(", ").toUpperCase()}));
    openAction(t("browserRestore"), lines.join("\n\n"), null);
  }
}

async function saved(action, payload) {
  if (action !== "save-note" && !state.agentLaunchersOnly) {
    const error = new Error("agent_launchers_restart");
    error.code = "agent_launchers_restart";
    throw error;
  }
  const revision = state.revision;
  const result = await request(action, payload);
  if (action === "save-note" || result.noteOnly) {
    if (result.backup) {
      const node = result.note && state.nodes.find(item => item.id === result.note.id);
      if (node && result.backupRecord && state.revision === revision) {
        node.note = result.note.text;
        state.revision = result.revision;
        state.backups = [result.backupRecord, ...state.backups]
          .sort((first, second) => second.created.localeCompare(first.created)).slice(0, 30);
        renderTable();
      } else if (state.revision !== result.revision) {
        await refresh({includeBrowser: false});
      }
    }
    toast(t(result.backup ? "noteSaved" : "noteUnchanged"));
    return;
  }
  await refresh();
  toast(t("saved", {backup: result.backup}));
}

function openNoteEditor(record, kind, target, path = "") {
  const form = $("#note-form");
  form.dataset.kind = kind;
  form.elements.id.value = record.id;
  form.elements.note.value = record.note ?? "";
  $("#note-target").textContent = target;
  const directory = $("#note-target-directory");
  directory.textContent = path;
  directory.hidden = !path;
  $("#note-error").textContent = "";
  $("#note-dialog").showModal();
  form.elements.note.focus();
}

async function saveEnvironmentNote(payload) {
  const revision = state.revision;
  const result = await request("agent-environment", {operation: "save-note", ...payload});
  if (result.changed) {
    const environment = state.agentEnvironments.find(item => item.id === result.id);
    if (environment && state.revision === revision) {
      environment.note = result.note;
      state.revision = result.revision;
      renderTable();
    } else if (state.revision !== result.revision) {
      await refresh({includeBrowser: false});
    }
  }
  toast(t(result.changed ? "noteSaved" : "noteUnchanged"));
}

async function handleTableAction(action, id) {
  if (action === "script-delete") {
    const revision = state.revision;
    openAction(t("deleteAgentScript"), `${t("deleteAgentScriptConfirm")}\n\n${scriptAbsolutePath(id)}`, async () => {
      await request("agent-script", {operation: "delete", file: id, revision});
      await refresh();
      toast(t("agentScriptDeleted"));
    }, true, "deleteAgentScript");
    return;
  }
  if (action.startsWith("script-")) {
    if (state.agentScriptActions) {
      const result = await request("agent-script", {operation: action.slice("script-".length), file: id});
      if (action === "script-run" && state.agentWindows && result.managed === false) toast(t("agentWindowUnmanaged"));
      return;
    }
    if (action === "script-folder") {
      const folder = /^startWtByProxyBat[\\/]/i.test(id) ? "agent-scripts" : "workbench";
      return request("open-folder", {folder});
    }
    toast(t("error.script_actions_restart"), true);
    return;
  }
  if (action.startsWith("env-")) {
    const environment = state.agentEnvironments.find(item => item.id === id);
    if (action === "env-note") return openNoteEditor(environment, "environment", environmentName(environment), environmentDirectory(environment));
    if (action === "env-edit") return openEnvironment(environment);
    if (action === "env-scripts") return openEnvironmentScripts(environment);
    if (action === "env-generate") return openEnvironmentGenerate(environment);
    if (action === "env-open") return withBusy(() => request("agent-environment", {operation: "open", id}));
    if (action === "env-remove") {
      const details = [t("removeEnvironmentConfirm", {name: environmentName(environment)}), environment.home, t("keepEnvironmentFiles")];
      openAction(t("removeEnvironment"), details.join("\n\n"), async () => {
        await request("agent-environment", {operation: "remove", id});
        await refresh();
      }, true, "removeEnvironmentRecord");
      return;
    }
  }
  if (action === "copy-node") {
    const node = state.nodes.find(item => item.id === id);
    if (node) {
      const {username, password} = await request("node-credentials", {id});
      await copyProxyText(`${nodeAddress(node)}:${username}:${password}`, t("remoteNode"));
    }
    return;
  }
  if (action === "copy-socks" || action === "copy-http") {
    const entry = state.entries.find(item => item.id === id);
    const protocol = action.slice("copy-".length);
    if (entry?.localEndpoints?.[protocol]) {
      const {text} = await request("local-endpoint", {id, protocol});
      await copyProxyText(text, t("localPorts"));
    }
    return;
  }
  if (action === "node-edit") return openNode(id);
  if (action === "node-note") {
    if (!state.nodeDetails) { toast(t("nodeDetailsRestart"), true); return; }
    const node = state.nodes.find(item => item.id === id);
    return openNoteEditor(node, "node", nodeAddress(node));
  }
  if (action === "add-http" || action === "add-port-pair") {
    const reuse = action === "add-http" ? state.entries.find(entry => entry.id === id) : null;
    const node = state.nodes.find(item => item.id === (reuse?.nodeId ?? id));
    if (!node) { toast(t("error.not_found"), true); return; }
    const title = reuse ? "addHttpPort" : node.entries.length ? "addLocalPortPair" : "addTerminalEntry";
    const note = reuse ? "addHttpPortConfirm" : node.entries.length ? "addLocalPortPairConfirm" : "assignPortsConfirm";
    const params = {node: nodeAddress(node), socks: reuse && hostPort(reuse.localHost, reuse.socksPort)};
    const payload = {nodeId: node.id, kind: "terminal"};
    if (reuse) payload.reuseSocksId = reuse.id;
    openAction(t(title), t(note, params), () => saved("save-entry", payload));
    return;
  }
  if (action === "edit-socks" || action === "edit-http") return openEntry(id, action.slice("edit-".length));
  if (action === "entry-agent") {
    if (!state.agentEnvironments) { toast(t("agentEnvironmentRestart"), true); return; }
    const form = $("#agent-form");
    form.reset();
    form.elements.id.value = id;
    const entry = state.entries.find(item => item.id === id);
    const node = state.nodes.find(item => item.id === entry.nodeId);
    populateAgentEnvironmentOptions();
    $("#agent-target-ip").textContent = node.host;
    $("#agent-error").textContent = "";
    agentChoiceChanged();
    $("#agent-dialog").showModal();
    return;
  }
  if (action === "node-delete") {
    const node = state.nodes.find(n => n.id === id);
    openAction(t("deleteNode"), t("deleteNodeConfirm", {ip: node.host, count: node.entries.length}), () => saved("delete-node", {id}), true);
  }
  if (action === "entry-delete") {
    const entry = state.entries.find(e => e.id === id);
    openAction(t("deleteEntry"), t("deleteEntryConfirm", {port: entry.socksPort}), async () => {
      await saved("delete-entry", {id});
      $("#entry-dialog").close();
    }, true);
  }
  if (action === "restore") openAction(t("restore"), t("restoreConfirm", {backup: id}), () => saved("restore", {backup: id}), true);
  if (action === "node-test") return testNode(id);
}

async function testNode(id) {
  if (!state.nodeDetails) { toast(t("nodeDetailsRestart"), true); return false; }
  if (activeNodeTests.has(id)) return false;
  const entries = state.entries.filter(entry => entry.nodeId === id);
  if (!entries.length) return false;
  const {revision} = state;
  activeNodeTests.add(id);
  refreshNodeTests();
  try {
    await Promise.all(entries.map(async entry => {
      try {
        const {display} = await request("test", {id: entry.id, revision, record: true});
        acceptNodeDisplay(display);
      } catch (error) {
        toast(errorText(error), true);
      }
    }));
  } finally {
    activeNodeTests.delete(id);
    refreshNodeTests();
  }
  return true;
}

async function retryFailedNodes() {
  if (!state?.nodeDetails || retestBatch) return;
  const query = $("#search").value.trim().toLowerCase();
  const jobs = failedRetestJobs(matchingNodeGroups(nodeGroups(), query));
  if (!jobs.length) return;
  const configRevision = state.configRevision;
  const batch = {total: jobs.length, processed: 0, retested: 0};
  retestBatch = batch;
  renderRetestButton(0);
  const worker = async () => {
    while (jobs.length) {
      const ids = jobs.shift();
      let tested = false;
      for (const id of ids) {
        if (state.configRevision !== configRevision) break;
        if (await testNode(id)) tested = true;
      }
      batch.processed++;
      if (tested) batch.retested++;
      if (tab === "nodes") renderRetestButton(0);
    }
  };
  try {
    await Promise.all(Array.from({length: Math.min(3, batch.total)}, worker));
  } finally {
    retestBatch = null;
    refreshNodeTests();
  }
  const skipped = batch.total - batch.retested;
  toast(t(skipped ? "retestFinishedWithSkipped" : "retestFinished", {count: batch.retested, skipped}));
}

function populateAgentEnvironmentOptions(selected = "") {
  const select = $("#agent-form").elements.environmentId;
  const richOptions = supportsOptionGraphics(select);
  const options = [new Option(t("selectAgentEnvironment"), "")];
  for (const environment of state.agentEnvironments || []) {
    const label = `${environmentName(environment)} · ${AGENT_NAMES[environment.agent]}`;
    const directory = environmentDirectory(environment);
    const option = new Option(richOptions ? label : `${label} · ${directory}`, environment.id);
    option.disabled = !environment.available;
    if (richOptions) setOptionGraphic(option, agentLogo(environment.agent), directory);
    options.push(option);
  }
  Array.from(select.options).forEach(option => option.remove());
  select.append(...options);
  select.value = selected;
  $("#agent-create-environment").disabled = !state.agentDirectoryPicker;
}

async function agentChoiceChanged() {
  const form = $("#agent-form");
  const sequence = ++nodeAgentPreview;
  const select = form.elements.environmentId;
  const environment = state.agentEnvironments?.find(item => item.id === select.value);
  const submit = $('button[type="submit"]', form);
  submit.disabled = true;
  $("#agent-script-preview").textContent = "";
  $("#agent-existing-home").classList.toggle("hidden", !environment || supportsOptionGraphics(select));
  $("#agent-error").textContent = "";
  if (!environment) return;
  $("#agent-existing-home").textContent = environmentDirectory(environment);
  $("#agent-script-preview").textContent = t("loading");
  try {
    const result = await request("agent-environment", {operation: "preview", id: environment.id, entryIds: [form.elements.id.value]});
    if (sequence !== nodeAgentPreview) return;
    $("#agent-script-preview").textContent = result.files[0].filename;
    submit.disabled = false;
  } catch (error) {
    if (sequence !== nodeAgentPreview) return;
    $("#agent-script-preview").textContent = "";
    $("#agent-error").textContent = errorText(error);
  }
}

function showEnvironmentExports(files) {
  const acp = files.some(file => file.client);
  openAction(t("scriptGenerated"), t(acp ? "antigravityAcpReady" : "generatedScriptActionsHint"), null);
  $("#action-detail").innerHTML = `<ul class="launcher-files generated-files">${files.map(file =>
    `<li class="script-name">${scriptRecord(file.file, {agent: file.agent})}${file.client ? `<p class="form-note">${t("antigravityAcpClientConfig")}</p>
      <pre class="agent-client-config">${escapeHtml(JSON.stringify(file.client, null, 2))}</pre>` : ""}</li>`).join("")}</ul>`;
}

function renderScriptAppButtons() {
  wtHistory.refreshLogos();
  for (const control of $$("[data-script-app]")) {
    const field = control.dataset.scriptApp;
    const image = state.scriptAppIcons?.[field] || (field === "editor" ? state.scriptEditorIcon : "");
    setLabel(control, t(control.dataset.i18n), image);
    const path = state.scriptAppPaths?.[field];
    if (path) control.dataset.tooltip = path;
    else delete control.dataset.tooltip;
  }
}

function renderUpstream() {
  const {status, upstreamSettings, upstreamLastTest} = state;
  const upstream = status.upstream;
  const app = $("#upstream-label");
  const folder = $("#upstream-app-folder");
  const path = upstream?.applicationPath;
  const name = upstream?.name || t("upstream");
  setLabel(app, t("upstream"), upstream?.icon);
  app.disabled = !upstream?.canOpenApp;
  folder.disabled = !path;
  app.setAttribute("aria-label", app.disabled ? t("upstream") : t("upstreamOpenApp", {name}));
  folder.setAttribute("aria-label", t("upstreamOpenFolder", {name}));
  if (!app.disabled) app.dataset.tooltip = app.getAttribute("aria-label") + "\n" + path;
  else delete app.dataset.tooltip;
  if (path) folder.dataset.tooltip = folder.getAttribute("aria-label") + "\n" + path.replace(/[^\\/]+$/, "");
  else delete folder.dataset.tooltip;
  const address = upstreamSettings?.host ? hostPort(upstreamSettings.host, upstreamSettings.port) : "";
  $("#upstream-status").textContent = t(!address ? "upstreamDirect" : upstream?.verified ? "upstreamVerified" : status.upstreamReady ? "connected" : "notListening");
  $("#upstream-status").className = !address || status.upstreamReady ? "good" : "warn";
  $("#upstream-detail").textContent = address ? [upstream?.name, address].filter(Boolean).join(" · ") : "—";
  const lastTest = $("#upstream-last-test");
  const at = upstreamLastTest?.at;
  lastTest.innerHTML = Number.isFinite(at)
    ? `${escapeHtml(t("upstreamLastTest"))} <time datetime="${new Date(at).toISOString()}"${tooltipAttributes(
      t("lastTestTime", {time: testTime(upstreamLastTest, true)}), true)}><span>${escapeHtml(testAgeLabel(at))}</span></time>`
    : "";
  renderUpstreamProbe($("#upstream-card-result"), upstreamLastTest, upstream?.name);
  renderUpstreamTestButtons();
}

function upstreamProbeDetails(result) {
  if (result?.error) return `<small class="warn"${tooltipAttributes(result.error.detail)}>${escapeHtml(t(`error.${result.error.code}`))}</small>`;
  if (!result?.ip) return '<div class="upstream-probe-main"></div>';
  const flag = exitFlag(exitRegion(result.location));
  const location = result.location || t("locationFailed");
  const [place, ...carrier] = location.split(/\s{2,}/);
  const latency = probeLatency(result);
  return `<div class="upstream-probe-main"><span class="upstream-probe-address">${flag}<code${tooltipAttributes(result.ip, true)}>${escapeHtml(result.ip)}</code></span>
    ${latency ? `<span class="upstream-probe-latency"${tooltipAttributes(t("testLatencyHint"))}>${escapeHtml(latency)}</span>` : ""}
    <span class="upstream-probe-location"${tooltipAttributes(result.location, true)}>${escapeHtml(place)}${carrier.length ?
      ` <span class="upstream-probe-carrier">· ${escapeHtml(carrier.join(" "))}</span>` : ""}</span></div>`;
}

function renderUpstreamProbe(element, result, app) {
  const automatic = t("upstreamRoutingResult", {app: result?.app || app || t("upstreamProxyApp")});
  element.innerHTML = [[automatic, result], [t("upstreamV2rayNodeResult"), result?.v2rayNode]].map(([label, probe]) =>
    `<div class="upstream-probe-item"><span class="upstream-probe-title"${tooltipAttributes(label)}>${escapeHtml(label)}</span>${upstreamProbeDetails(probe)}</div>`).join("");
  $$(".test-exit-flag", element).forEach(positionExitFlag);
}

function upstreamAddress(target) {
  const host = target?.host?.trim().replace(/^\[|\]$/g, "");
  const port = Number(target?.port);
  return host && Number.isInteger(port) && port > 0 && port <= 65535
    ? hostPort(host.toLowerCase() === "localhost" ? "127.0.0.1" : host, port) : "";
}

function upstreamFormTarget() {
  const {direct, host, port} = $("#upstream-form").elements;
  if (direct.checked) return {};
  return {host: host.value, port: port.value};
}

function renderUpstreamTestButtons() {
  for (const [button, target] of [[$("#upstream-test-current"), state?.upstreamSettings], [$("#upstream-test"), upstreamFormTarget()]]) {
    const address = upstreamAddress(target);
    const testing = !!address && address === activeUpstreamTest;
    button.disabled = !address || !!activeUpstreamTest;
    if (testing) button.setAttribute("aria-busy", "true");
    else button.removeAttribute("aria-busy");
    setLabel(button, t(testing ? "upstreamTesting" : button.dataset.i18n));
  }
}

function renderUpstreamDialogProbe() {
  const address = upstreamAddress(upstreamFormTarget());
  const current = address && address === upstreamAddress(state?.upstreamSettings);
  const result = current ? state.upstreamLastTest : draftUpstreamTest?.address === address ? draftUpstreamTest.result : null;
  const app = current ? state.status.upstream?.name : $("#upstream-candidate").selectedOptions[0]?.dataset.client;
  renderUpstreamProbe($("#upstream-test-result"), result, app);
  renderUpstreamTestButtons();
}

async function runUpstreamTest(target) {
  const address = upstreamAddress(target);
  if (!address || activeUpstreamTest) return;
  activeUpstreamTest = address;
  renderUpstreamTestButtons();
  const dialogShowsTarget = () => $("#upstream-dialog").open && upstreamAddress(upstreamFormTarget()) === address;
  if (dialogShowsTarget()) $("#upstream-error").textContent = "";
  try {
    const response = await request("upstream", {operation: "test", ...target});
    const result = {...response, at: response.at ?? Date.now()};
    const savedAddress = upstreamAddress(result) || address;
    draftUpstreamTest = {address, result};
    if (savedAddress === upstreamAddress(state.upstreamSettings)) {
      state.upstreamLastTest = result;
      renderUpstream();
      if (dialogShowsTarget()) renderUpstreamDialogProbe();
      const latest = await request("state").catch(() => null);
      if (latest?.revision === state.revision && savedAddress === upstreamAddress(state.upstreamSettings)) {
        state.upstreamLastTest = latest.upstreamLastTest || result;
        state.status.upstream = latest.status.upstream;
        state.status.upstreamReady = latest.status.upstreamReady;
        renderUpstream();
      }
    }
    if (dialogShowsTarget()) renderUpstreamDialogProbe();
  } catch (error) {
    if (dialogShowsTarget()) $("#upstream-error").textContent = errorText(error);
    else toast(errorText(error), true);
  } finally {
    activeUpstreamTest = "";
    renderUpstreamTestButtons();
  }
}

function chooseUpstreamCandidate(source) {
  const option = source.selectedOptions[0];
  if (!option?.value) { $("#upstream-advanced").open = true; return; }
  const form = $("#upstream-form");
  const {host, port, direct} = form.elements;
  direct.checked = false;
  syncUpstreamMode(form);
  host.value = option.dataset.host;
  port.value = option.dataset.port;
  $("#upstream-listener").value = option.value;
  const apps = $("#upstream-candidate");
  apps.value = [...apps.options].find(item => item.dataset.client === option.dataset.client)?.value || "";
  $("#upstream-detection-status").textContent = "";
  $("#upstream-error").textContent = "";
  renderUpstreamDialogProbe();
}

async function detectUpstream() {
  const dialog = $("#upstream-dialog");
  const sequence = ++upstreamDetection;
  const settings = $("#upstream-settings");
  const mask = $("#upstream-detection-mask");
  const close = $(".dialog-heading .close", dialog);
  const priorFocus = settings.contains(document.activeElement) ? document.activeElement : null;
  const message = $("#upstream-detection-status");
  const select = $("#upstream-candidate");
  const listeners = $("#upstream-listener");
  const {host, port} = $("#upstream-form").elements;
  const original = hostPort(host.value, port.value);
  if (priorFocus) close.focus();
  settings.inert = true;
  settings.setAttribute("aria-busy", "true");
  mask.classList.remove("hidden");
  try {
    const {candidates} = await request("upstream", {operation: "detect"});
    if (!dialog.open || sequence !== upstreamDetection) return;
    const current = hostPort(host.value, port.value);
    const defaults = {"v2rayN": 10808, "Clash Verge Rev": 7897};
    const preferred = new Map();
    const options = candidates.map(candidate => {
      const address = hostPort(candidate.host, candidate.port);
      const option = new Option(`${candidate.name} · ${address}`, address);
      option.dataset.host = candidate.host;
      option.dataset.port = candidate.port;
      option.dataset.client = candidate.name;
      const previous = preferred.get(candidate.name);
      if (!previous || address === current ||
          previous.value !== current && candidate.port === defaults[candidate.name]) {
        const app = option.cloneNode(true);
        app.text = candidate.name;
        if (supportsOptionGraphics(select)) setOptionGraphic(app, applicationIcon(candidate.icon) || icon("plug"));
        preferred.set(candidate.name, app);
      }
      return option;
    });
    [...listeners.options].slice(1).forEach(option => option.remove());
    listeners.append(...options);
    [...select.options].slice(1).forEach(option => option.remove());
    select.append(...preferred.values());
    const match = [...preferred.values()].find(option => option.value === current);
    select.value = match?.value || "";
    listeners.value = match?.value || "";
    if (!$("#upstream-form").elements.direct.checked && !match && current === original && preferred.size === 1) {
      select.selectedIndex = 1;
      chooseUpstreamCandidate(select);
    }
    message.textContent = match ? t("upstreamKeepCurrent") :
      candidates.length ? (select.value ? t("upstreamRecommended") : t("upstreamChooseApp")) : t("upstreamDetectEmpty");
    if (!candidates.length) $("#upstream-advanced").open = true;
    renderUpstreamDialogProbe();
  } catch (error) {
    if (dialog.open && sequence === upstreamDetection) message.textContent = errorText(error);
  } finally {
    if (sequence === upstreamDetection) {
      settings.inert = false;
      settings.removeAttribute("aria-busy");
      mask.classList.add("hidden");
      if (dialog.open && priorFocus && document.activeElement === close) priorFocus.focus();
    }
  }
}

function syncUpstreamMode(form) {
  const {direct, host, port} = form.elements;
  host.disabled = port.disabled = direct.checked;
  $("#upstream-test").disabled = direct.checked;
}

function openUpstream() {
  if (!state?.upstreamSettings) { toast(t("upstreamRestart"), true); return; }
  const form = $("#upstream-form");
  for (const select of [$("#upstream-candidate"), $("#upstream-listener")]) {
    [...select.options].slice(1).forEach(option => option.remove());
    select.value = "";
  }
  $("#upstream-advanced").open = !!state.needsSetup;
  form.elements.host.value = state.upstreamSettings.host || "127.0.0.1";
  form.elements.port.value = state.upstreamSettings.port ?? "";
  form.elements.core.value = state.corePath;
  form.elements.direct.checked = !state.upstreamSettings.host;
  syncUpstreamMode(form);
  $("#upstream-error").textContent = "";
  $("#upstream-setup").classList.toggle("hidden", !state.needsSetup);
  renderUpstreamDialogProbe();
  $("#upstream-dialog").showModal();
  detectUpstream();
}

async function openScriptApp(control) {
  if (!state?.scriptAppIcons) { toast(t("error.script_actions_restart"), true); return; }
  const form = $("#script-apps-form");
  const field = control.dataset.scriptApp;
  const options = await withBusy(() => request("agent-script", {operation: "apps"}));
  const defaultPath = options.defaults[field];
  const path = options.values[field] || defaultPath;
  form.elements.field.value = field;
  form.elements.path.value = path;
  form.dataset.defaultPath = defaultPath;
  const title = $("#script-app-title");
  title.dataset.icon = control.dataset.icon;
  setLabel(title, t(control.dataset.i18n), options.icons[field]);
  const note = $("#script-app-default");
  note.textContent = defaultPath ? (path !== defaultPath ? t("scriptAppDefault", {path: defaultPath}) : "") :
    t("scriptTerminalNotFound");
  note.hidden = !note.textContent;
  $("#script-apps-error").textContent = "";
  $("#script-apps-dialog").showModal();
}

async function initialize() {
  history.scrollRestoration = "manual";
  initNodeOrdering();
  const view = readPageView();
  restorePageInputs(view);
  window.addEventListener("pagehide", rememberPageView);
  window.addEventListener("popstate", navigateToLocation);
  window.addEventListener("hashchange", navigateToLocation);
  document.addEventListener("visibilitychange", updateTestAgeLabels);
  setInterval(updateTestAgeLabels, 15_000);
  try {
    await withBusy(async () => {
      await localize();
      await renewWorkbenchSession();
      await refresh();
    });
    restorePageScroll(view);
  } catch (error) {
    toast(errorText(error), true);
  }
  workbenchTimer = setTimeout(watchWorkbench, 5000);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) watchWorkbench();
  });
  if (token) refreshTerminalPolicy().catch(() => {});
  $("#loading").addEventListener("cancel", event => event.preventDefault());
  $$("[data-close]").forEach(button => button.addEventListener("click", () => $(`#${button.dataset.close}`).close()));
  $$("[data-tab]").forEach(button => button.addEventListener("click", () => {
    if (tab === button.dataset.tab) return;
    history.pushState(null, "", TAB_HASHES[button.dataset.tab]);
    navigateToLocation();
  }));
  $$("[data-open-folder]").forEach(button => button.addEventListener("click", async () => {
    try {
      await withBusy(() => request("open-folder", {folder: button.dataset.openFolder}));
    } catch (error) { toast(errorText(error), true); }
  }));
  $("#terminal-policy").addEventListener("click", () => {
    openTerminalPolicyRepair().catch(error => toast(errorText(error), true));
  });
  $("#stop-workbench").addEventListener("click", async event => {
    if (!window.confirm(t("stopWorkbenchConfirm"))) return;
    const button = event.currentTarget;
    button.disabled = true;
    try {
      await request("stop-workbench", {});
      workbenchStopped = true;
      taskbarStatus.disconnected();
      workbenchConnection("workbenchStopped");
    } catch (error) {
      toast(errorText(error), true);
    } finally {
      button.disabled = false;
    }
  });
  $("#minimize-terminals").addEventListener("click", async event => {
    const control = event.currentTarget;
    control.disabled = true;
    control.setAttribute("aria-busy", "true");
    try {
      const result = await request("agent-script", {operation: "minimize-windows"});
      const message = result.failed ? "minimizeTerminalsFailed" : result.minimized ? "terminalsMinimized" : "noTerminalsToMinimize";
      toast(t(message, result), result.failed > 0);
    } catch (error) { toast(errorText(error), true); }
    finally {
      control.removeAttribute("aria-busy");
      control.disabled = !state?.agentWindows;
    }
  });
  $$("[data-browser-action]").forEach(button => button.addEventListener("click", () => {
    handleBrowserAction(button.dataset.browserAction).catch(error => toast(errorText(error), true));
  }));
  $("#browser-toggle").addEventListener("click", () => toggleBrowserDefault().catch(error => toast(errorText(error), true)));
  window.addEventListener("focus", () => {
    if (token && !busyCount) refreshBrowserStatus();
    if (state?.nodeDisplay) syncNodeDisplay().catch(() => {});
  });
  $("#search").addEventListener("input", () => {
    renderTable();
    rememberPageView();
  });
  $("#node-region-filter").addEventListener("change", event => {
    nodeFilters.region = event.target.value;
    renderTable();
    rememberPageView();
  });
  $("#node-test-filter").addEventListener("change", event => {
    nodeFilters.status = event.target.value;
    renderTable();
    rememberPageView();
  });
  $("#retry-failed").addEventListener("click", () => retryFailedNodes().catch(error => toast(errorText(error), true)));
  $("#refresh").addEventListener("click", () => withBusy(async () => {
    await Promise.all([refresh(), refreshTerminalPolicy().catch(() => {})]);
  }).catch(error => toast(errorText(error), true)));
  $("#upstream-configure").addEventListener("click", openUpstream);
  for (const [selector, operation] of [["#upstream-label", "open-app"], ["#upstream-app-folder", "open-app-folder"]]) {
    const control = $(selector);
    control.addEventListener("click", async () => {
      const applicationPath = state?.status.upstream?.applicationPath;
      if (!applicationPath) return;
      control.disabled = true;
      try {
        await request("upstream", {operation, applicationPath});
      } catch (error) {
        toast(errorText(error), true);
      } finally {
        renderUpstream();
      }
    });
  }
  $("#upstream-test-current").addEventListener("click", () => runUpstreamTest(state?.upstreamSettings));
  $("#upstream-detect").addEventListener("click", detectUpstream);
  for (const select of [$("#upstream-candidate"), $("#upstream-listener")]) {
    select.addEventListener("change", event => chooseUpstreamCandidate(event.currentTarget));
  }
  const upstreamForm = $("#upstream-form");
  upstreamForm.elements.direct.addEventListener("change", () => {
    syncUpstreamMode(upstreamForm);
    if (!upstreamForm.elements.direct.checked) $("#upstream-advanced").open = true;
    renderUpstreamDialogProbe();
  });
  upstreamForm.addEventListener("invalid", () => { $("#upstream-advanced").open = true; }, true);
  upstreamForm.addEventListener("input", event => {
    if (!["host", "port"].includes(event.target.name)) return;
    $("#upstream-candidate").value = "";
    $("#upstream-listener").value = "";
    $("#upstream-error").textContent = "";
    renderUpstreamDialogProbe();
  });
  $("#upstream-pick-core").addEventListener("click", async () => {
    try {
      const {path} = await withBusy(() => request("upstream", {operation: "pick-core", language}));
      if (path) upstreamForm.elements.core.value = path;
    } catch (error) { $("#upstream-error").textContent = errorText(error); }
  });
  $("#upstream-test").addEventListener("click", () => {
    const {host, port} = upstreamForm.elements;
    if (!host.reportValidity() || !port.reportValidity()) return;
    runUpstreamTest(upstreamFormTarget());
  });
  upstreamForm.addEventListener("submit", async event => {
    event.preventDefault();
    const values = Object.fromEntries(new FormData(upstreamForm));
    $("#upstream-error").textContent = "";
    try {
      const result = await withBusy(async () => {
        const saved = await request("upstream", {operation: "save", ...values, direct: upstreamForm.elements.direct.checked});
        await refresh();
        return saved;
      });
      $("#upstream-dialog").close();
      toast(t(result.ip && !result.backup ? "upstreamTestPassed" : "upstreamSaved", {ip: result.ip}));
    } catch (error) { $("#upstream-error").textContent = errorText(error); }
  });
  $$("[data-script-app]").forEach(control => control.addEventListener("click", () => {
    openScriptApp(control).catch(error => toast(errorText(error), true));
  }));
  const scriptAppForm = $("#script-apps-form");
  $("#script-app-pick").addEventListener("click", async () => {
    const field = scriptAppForm.elements.field.value;
    $("#script-apps-error").textContent = "";
    try {
      const result = await withBusy(() => request("agent-script", {operation: "pick-app", field, language}));
      if (result.path) scriptAppForm.elements.path.value = result.path;
    } catch (error) { $("#script-apps-error").textContent = errorText(error); }
  });
  $("#script-app-reset").addEventListener("click", () => {
    scriptAppForm.elements.path.value = scriptAppForm.dataset.defaultPath;
    $("#script-apps-error").textContent = "";
  });
  scriptAppForm.addEventListener("submit", async event => {
    event.preventDefault();
    const values = Object.fromEntries(new FormData(event.currentTarget));
    $("#script-apps-error").textContent = "";
    try {
      const result = await withBusy(() => request("agent-script", {operation: "save-apps", ...values}));
      state.scriptAppIcons = result.icons;
      state.scriptAppPaths = result.paths;
      state.scriptEditorIcon = result.editorIcon;
      $("#script-apps-dialog").close();
      renderScriptAppButtons();
      renderTable();
      toast(t("scriptAppsSaved"));
    } catch (error) { $("#script-apps-error").textContent = errorText(error); }
  });
  $("#add").addEventListener("click", () => tab === "agentEnvironments" ? openEnvironment() : openNode());
  $("#agent-register").addEventListener("click", openEnvironmentRegistration);
  $("#agent-scan").addEventListener("click", async () => {
    try {
      await withBusy(async () => {
        await request("agent-environment", {operation: "scan"});
        await refresh();
      });
      toast(t("agentScanComplete"));
    } catch (error) { toast(errorText(error), true); }
  });
  $("#language").addEventListener("change", async event => {
    language = event.target.value;
    localStorage.setItem("proxy-manager-language", language);
    try { await withBusy(async () => { await localize(); render(); renderBrowserStatus(); }); }
    catch (error) { toast(errorText(error), true); }
  });
  $("#parse").addEventListener("click", async () => {
    try {
      const result = await withBusy(() => request("parse", {line: $("#node-line").value}));
      const {elements} = $("#node-form");
      for (const key of ["host", "port", "username"]) elements[key].value = result[key];
      elements.proxyCredential.value = result.password;
      $("#node-line").value = "";
      $("#node-error").textContent = "";
    } catch (error) { $("#node-error").textContent = errorText(error); }
  });
  $("#node-form").addEventListener("submit", async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const {proxyCredential, ...payload} = Object.fromEntries(new FormData(form));
    payload.password = proxyCredential;
    if (!payload.id) {
      payload.createSocks = false;
      payload.createTerminal = true;
    }
    try {
      await withBusy(async () => {
        await saved("save-node", payload);
        $("#node-dialog").close();
        form.reset();
      });
    } catch (error) { $("#node-error").textContent = errorText(error); }
  });
  $("#note-form").addEventListener("submit", async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const payload = Object.fromEntries(new FormData(form));
    const environment = form.dataset.kind === "environment";
    try {
      await withBusy(async () => {
        if (environment) await saveEnvironmentNote(payload);
        else await saved("save-note", payload);
        $("#note-dialog").close();
      });
      $$(`[data-action=${environment ? "env-note" : "node-note"}]`).find(control => control.dataset.id === payload.id)?.focus({preventScroll: true});
    } catch (error) { $("#note-error").textContent = errorText(error); }
  });
  $("#entry-form").addEventListener("submit", async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const payload = Object.fromEntries(new FormData(form));
    const protocol = "socksPort" in payload ? "socks" : "http";
    try {
      const entry = state.entries.find(item => item.id === payload.id);
      if (!entry) { $("#entry-error").textContent = t("error.not_found"); return; }
      payload.socksPort ??= entry.socksPort;
      if (entry.httpPort) payload.httpPort ??= entry.httpPort;
      await withBusy(async () => {
        await saved("save-entry", payload);
        $("#entry-dialog").close();
      });
      $$(`[data-action="edit-${protocol}"]`).find(control =>
        control.dataset.id === payload.id)?.focus({preventScroll: true});
    } catch (error) { $("#entry-error").textContent = errorText(error); }
  });
  $("#agent-create-environment").addEventListener("click", () => openEnvironment());
  $("#agent-form").elements.environmentId.addEventListener("change", agentChoiceChanged);
  $("#agent-form").addEventListener("submit", async event => {
    event.preventDefault();
    const payload = Object.fromEntries(new FormData(event.currentTarget));
    try {
      const result = await withBusy(async () => {
        const generated = await request("agent-environment", {operation: "generate", id: payload.environmentId, entryIds: [payload.id]});
        await refresh();
        return generated;
      });
      $("#agent-dialog").close();
      showEnvironmentExports(result.files);
    } catch (error) { $("#agent-error").textContent = errorText(error); }
  });
  $("#environment-form").elements.agent.addEventListener("change", previewEnvironmentPath);
  $("#environment-parent-pick").addEventListener("click", async () => {
    try {
      const result = await withBusy(() => request("agent-environment", {operation: "pick-folder", mode: "parent", language}));
      if (!result.path) return;
      $("#environment-form").elements.parent.value = result.path;
      await previewEnvironmentPath();
    } catch (error) { $("#environment-error").textContent = errorText(error); }
  });
  $("#environment-form").addEventListener("submit", async event => {
    event.preventDefault();
    const payload = Object.fromEntries(new FormData(event.currentTarget));
    const operation = payload.id ? "rename" : "create";
    try {
      const result = await withBusy(async () => {
        const saved = await request("agent-environment", {operation, ...payload});
        await refresh();
        return saved;
      });
      $("#environment-dialog").close();
      if ($("#agent-dialog").open) {
        populateAgentEnvironmentOptions(result.id);
        agentChoiceChanged();
      } else {
        toast(t("environmentSaved"));
      }
    } catch (error) {
      if (error.code === "environment_directory_changed" && operation === "create") await previewEnvironmentPath();
      $("#environment-error").textContent = errorText(error);
    }
  });
  $("#register-directory-pick").addEventListener("click", () => selectEnvironmentSource("register"));
  $("#register-bat-pick").addEventListener("click", () => selectEnvironmentSource("bat"));
  $("#environment-register-form").addEventListener("submit", async event => {
    event.preventDefault();
    const payload = Object.fromEntries(new FormData(event.currentTarget));
    try {
      await withBusy(async () => {
        await request("agent-environment", {operation: "register", ...payload});
        await refresh();
      });
      $("#environment-register-dialog").close();
      toast(t("environmentRegistered"));
    } catch (error) { $("#register-environment-error").textContent = errorText(error); }
  });
  $("#environment-target-list").addEventListener("change", updateEnvironmentPreview);
  $("#environment-generate-form").addEventListener("submit", async event => {
    event.preventDefault();
    const payload = environmentGenerationPayload(event.currentTarget, "generate");
    try {
      const result = await withBusy(async () => {
        const generated = await request("agent-environment", payload);
        await refresh();
        return generated;
      });
      $("#environment-generate-dialog").close();
      showEnvironmentExports(result.files);
    } catch (error) { $("#environment-generate-error").textContent = errorText(error); }
  });
  document.addEventListener("click", event => {
    const button = event.target.closest("button[data-action]");
    if (button) handleTableAction(button.dataset.action, button.dataset.id).catch(error => toast(errorText(error), true));
  });
  $("#action-confirm").addEventListener("click", async () => {
    const handler = actionHandler;
    if (!handler) return;
    try {
      await withBusy(handler);
      $("#action-dialog").close();
    } catch (error) { $("#action-description").textContent = errorText(error); }
  });
  $("#apply").addEventListener("click", () => openAction(t("apply"), t("applyConfirm"), async () => {
    const result = await request("apply", {});
    await refresh();
    toast(t("applied"));
    console.info(result.output);
  }));
  if (state?.needsSetup) openUpstream();
}

document.addEventListener("DOMContentLoaded", initialize);
