"use strict";

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));
const escapeHtml = value => String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
let state = null;
let messages = {};
let language = localStorage.getItem("proxy-manager-language") || "zh";
const TAB_HASHES = {settings:"#settings",nodes: "#nodes", agentEnvironments: "#agent-environments", terminals: "#terminals", wtHistory: "#message-history", backups: "#backups"};
const tabFromLocation = () => Object.keys(TAB_HASHES).find(key => TAB_HASHES[key] === location.hash) || "terminals";
let tab = tabFromLocation();
let token = "", serviceInfo;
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

function showServiceInfo({version, startedAt}) {
  const start = startedAt?.slice(0, 19).replace("T", " ");
  for (const el of $$(".service-version")) el.textContent = version || "—";
  for (const el of $$(".service-start")) {
    const compact = !!el.closest(".sidebar");
    el.textContent = start ? (compact ? start.slice(5) : start) : t("servicePending");
    if (start) el.dateTime = startedAt;
    else el.removeAttribute("datetime");
    if (compact && start) el.dataset.tooltip = t("serviceHeading") + " · " + start;
    else delete el.dataset.tooltip;
  }
}

async function renewWorkbenchSession(signal) {
  const session = await request("session", undefined, signal);
  if (token && token !== session.token) sessionNeedsRefresh = true;
  if (token !== session.token) {
    serviceInfo = {version:session.version, startedAt:session.startedAt};
    showServiceInfo(serviceInfo);
  }
  token = session.token;
  $("#stop-workbench").classList.toggle("hidden", !session.managed);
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
let environmentPathPreview = 0;
let upstreamDetection = 0;
let activeUpstreamTest = "";
let draftUpstreamTest = null;
let terminalPolicy = null, policyCheck = 0, policyUnavailable = false;
const activeNodeTests = new Set();
const TEST_AGE_FORMATS = {
  zh: new Intl.RelativeTimeFormat("zh-CN", {style: "short"}),
  en: new Intl.RelativeTimeFormat("en", {style: "short"}),
};
const NODE_TEST_STATUSES = ["passed", "failed", "incomplete", "stale", "untested"];
const nodeFilters = {region: "", status: ""};
let retestBatch = null;
const ICONS = {
  gear: '<circle cx="12" cy="12" r="3"/><path d="M10 2h4l.6 2.5 2 .9 2.4-1.2 2.8 3-1.4 2.3.6 1.7 2 1v3l-2.7.6-1.2 2 1 2-3 2.1-2.6-1.5-2 .5-1 2H8l-.7-3-2-1-2 .5-2-3 1.4-2-.3-2L1 11V8l3-.6 1.6-2 .1-1.7L9 3z"/>',
  layers: '<path d="m12 3 10 5-10 5L2 8zM2 12l10 5 10-5M2 16l10 5 10-5"/>',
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
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v6m0-10v.5"/>',
  help: '<circle cx="12" cy="12" r="9"/><path d="M9.5 9a2.5 2.5 0 0 1 5 0c0 2-2.5 2-2.5 4m0 3h.01"/>',
  folder: '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1z"/>',
  shield: '<path d="M12 3l8 3v6c0 4-3 7-8 9-5-2-8-5-8-9V6z"/><path d="m9 12 2 2 4-4"/>',
  refresh: '<path d="M20 7v5h-5m-11 5v-5h5"/><path d="M5 10a7 7 0 0 1 12-4l3 4M4 14l3 4a7 7 0 0 0 12-4"/>',
  power: '<path d="M12 3v9m5-6a8 8 0 1 1-10 0"/>',
  powerOff: '<path d="M12 3v6m5-3a8 8 0 0 1 2.6 10m-2.1 2.8A8 8 0 0 1 7 6M3 3l18 18"/>',
  chart: '<path d="M2 12h4l3-6 4 12 3-6h6"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  terminal: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m7 9 3 3-3 3m6 0h4"/>',
  panes: '<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M3 12h18M12 3v18"/>',
  single: '<rect x="3" y="4" width="18" height="16" rx="2"/>',
  columns: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M12 4v16"/>',
  rows: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 12h18"/>',
  rail: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16M6 8h.1m0 4h.1"/>',
  expand: '<path d="M4 9V4h5m6 0h5v5M4 15v5h5m6 0h5v-5"/>',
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
  "node-delete": "trash", "node-test": "chart",
  "copy-socks": "copy", "copy-http": "copy", "edit-socks": "edit", "edit-http": "edit", restore: "restore",
  "env-open": "folder",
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

const sidebarToggle = $("#sidebar-toggle");
const sidebarPreference = "proxy-manager-sidebar-collapsed";
document.body.classList.toggle("nav-compact",localStorage.getItem(sidebarPreference) === "1");
function displaySidebar() {
  const compact = document.body.classList.contains("nav-compact");
  const hint = t(compact ? "expandSidebar" : "collapseSidebar");
  sidebarToggle.dataset.icon = compact ? "right" : "left";
  sidebarToggle.setAttribute("aria-expanded",String(!compact));
  sidebarToggle.dataset.tooltip = hint;
  setLabel(sidebarToggle,hint);
  for (const link of $$(".sidebar .nav-button, #stop-workbench")) {
    if (compact) link.dataset.tooltip = link.textContent.trim();
    else delete link.dataset.tooltip;
  }
}
sidebarToggle.onclick = () => {
  const compact = document.body.classList.toggle("nav-compact");
  localStorage.setItem(sidebarPreference,compact ? "1" : "0");
  displaySidebar();
  window.dispatchEvent(new Event("resize"));
};

function folderLink(value, action) {
  const link = document.createElement("button");
  link.type = "button";
  link.className = "tooltip-folder";
  link.setAttribute("aria-label",t(action.type === "script" ? "openScriptFolderNamed" : "openEnvironmentFolderNamed", {name:value}));
  link.textContent = value;
  link.onclick = async () => {
    try {
      if (action.type === "cwd") await request("agent-script", {operation:"open-window-directory",id:action.id,directory:value});
      if (action.type === "environment") await request("agent-environment", {operation:"open",id:action.id});
      if (action.type === "script") await request("agent-script", {operation:"folder",file:action.file});
    } catch (error) { toast(errorText(error),true); }
  };
  return link;
}

function renderDetailFields(container, rows) {
  let interactive = false;
  container.replaceChildren();
  const fields = new Map([
    [t("termTitle"), "terminal"], [t("agentWindowAlias"), "edit"], [t("termType"), "panes"],
    [t("termCwd"), "folder"], [t("termAgentCwd"), "folder"], [t("termScript"), "file"], [t("termArgs"), "terminal"],
    [t("termWhen"), "clock"], [t("termNode"), "globe"],
    [t("termEnv"), "layers"], [t("environmentDirectory"), "folder"], [t("termState"), "activity"],
  ]);
  for (const [key, value, action, agent, network] of rows) {
    const name = document.createElement("span"), detail = document.createElement("bdi");
    const glyph = fields.get(key) || "note";
    name.innerHTML = (agent && agentLogo(agent)) || icon(glyph);
    name.append(key + ":");
    detail.dataset.field = glyph;
    if (action) {
      detail.append(folderLink(value,action));
      interactive = true;
    } else detail.textContent = value;
    if (key === t("termNode") && network) {
      detail.insertAdjacentHTML("afterbegin", addressFlag(network.region));
      detail.insertAdjacentHTML("beforeend", nodeMetrics(network));
      $$(".test-exit-flag", detail).forEach(positionExitFlag);
    }
    container.append(name, detail);
  }
  return interactive;
}

function initTooltips() {
  const tooltip = $("#tooltip");
  let target = null, closeTimer, interactive = false, lastX = 0;
  function hide() {
    clearTimeout(closeTimer);
    interactive = false;
    target?.removeAttribute("aria-describedby");
    target = null;
    tooltip.hidden = true;
  }
  function position() {
    const launcher = target.closest(".term-launcher");
    const anchor = (launcher || target.closest(".term-record") || target).getBoundingClientRect();
    const edge = launcher?.closest("#term-picker")?.getBoundingClientRect().right || anchor.right;
    const room = innerWidth - edge - 20;
    tooltip.style.maxWidth = launcher && room >= 240 ? Math.min(520, room) + "px" : "";
    const width = tooltip.offsetWidth;
    const height = tooltip.offsetHeight;
    const above = anchor.top - height - 6;
    const left = anchor.left + (anchor.width - width) / 2;
    if ((launcher || target.closest("#term-list,.nav-compact .sidebar")) && edge + width + 12 < innerWidth) {
      tooltip.style.left = edge + 8 + "px";
      tooltip.style.top = Math.max(8, Math.min(anchor.top,innerHeight-height-8)) + "px";
      return;
    }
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
    tooltip.classList.toggle("tooltip-fields", target.hasAttribute("data-tooltip-fields"));
    if (target.hasAttribute("data-tooltip-fields")) {
      interactive = renderDetailFields(tooltip, JSON.parse(target.dataset.tooltip));
    } else tooltip.textContent = target.dataset.tooltip;
    tooltip.classList.toggle("interactive",interactive);
    tooltip.setAttribute("role",interactive ? "group" : "tooltip");
    tooltip.hidden = false;
    if (target.getAttribute("aria-label") !== tooltip.textContent && target.textContent.trim() !== tooltip.textContent) {
      target.setAttribute("aria-describedby", tooltip.id);
    }
    position();
  }
  const hasKeyboardFocus = () => target === document.activeElement && target.matches(":focus-visible");
  function deferHide() {
    clearTimeout(closeTimer);
    if (!interactive) return hide();
    closeTimer = setTimeout(() => {
      if (!tooltip.matches(":hover") && !$(":focus-visible",tooltip) && !hasKeyboardFocus()) hide();
    }, 300);
  }
  document.addEventListener("pointermove", event => { lastX = event.clientX; }, {passive:true});
  document.addEventListener("pointerover", event => {
    if (event.pointerType === "touch") return;
    if (tooltip.contains(event.target)) { clearTimeout(closeTimer); return; }
    const next = event.target.closest("[data-tooltip]");
    if (target && next === target) { clearTimeout(closeTimer); return; }
    // Moving toward the directory links can cross the WT button or a neighboring launcher.
    if (interactive && next && target.closest(".term-launchers") && next.closest(".term-launchers") &&
        event.clientX >= lastX && event.clientX < tooltip.getBoundingClientRect().left) {
      clearTimeout(closeTimer);
      closeTimer = setTimeout(() => {
        if (next.matches(":hover")) show(next);
        else if (!tooltip.matches(":hover")) hide();
      },300);
      return;
    }
    show(next);
  });
  document.addEventListener("pointerout", event => {
    if (!target || hasKeyboardFocus()) return;
    if (tooltip.contains(event.target) && !tooltip.contains(event.relatedTarget)) deferHide();
    if (target.contains(event.target) && !target.contains(event.relatedTarget)) deferHide();
  });
  document.addEventListener("focusin", event => {
    if (tooltip.contains(event.target)) clearTimeout(closeTimer);
    else if (event.target.matches(":focus-visible")) show(event.target.closest("[data-tooltip]"));
  });
  document.addEventListener("focusout", event => {
    if (!tooltip.contains(event.relatedTarget) && !tooltip.matches(":hover")) hide();
  });
  document.addEventListener("pointerdown", event => {
    if (!tooltip.contains(event.target)) hide();
  });
  document.addEventListener("keydown", event => {
    if (event.key === "Escape") {
      if (tooltip.contains(event.target)) target?.focus({preventScroll:true});
      hide();
    } else if (interactive && event.key === "Tab") {
      const links = $$("button",tooltip);
      if (!event.shiftKey && event.target === target) {
        event.preventDefault();
        links[0].focus({preventScroll:true});
      } else if (event.target === (event.shiftKey ? links[0] : links.at(-1))) {
        if (event.shiftKey) event.preventDefault();
        target?.focus({preventScroll:true});
        hide();
      }
    }
  });
  function viewportChanged(event) {
    if (!target || event.target === tooltip) return;
    if (interactive && event.type === "scroll" && !event.target.contains(target)) return;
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

// Older running terminal hosts forward both blinking Codex title frames verbatim.
function windowPhase(row) {
  if (row.closed) return "";
  if (/^\s*(?:\[\s*[!.]\s*\]\s*)?action required(?=\s*(?:$|[|·:：—–]| - ))/i.test(row.title || "")) return "attention";
  return row.workState || (hasWindowReply(row) ? "done" : "");
}

function taskbarCounts(rows) {
  const counts = {working:0, attention:0, unknown:0, unread:0};
  for (const row of rows) {
    if (row.closed) continue;
    if (hasWindowReply(row)) counts.unread++;
    const phase = windowPhase(row);
    if (["working", "attention", "unknown"].includes(phase)) counts[phase]++;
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

const taskIcons = {working: "activity", done: "check", attention: "alert", unknown: "help"};
const taskLabel = phase => icon(taskIcons[phase]) + escapeHtml(t("windowTask." + phase));

function initScriptWindows() {
  const index = new Map(), streamIcons = new Map();
  let stream, streamToken;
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
  const searchText = value => String(value ?? "").normalize("NFKC").toLowerCase().replace(/[\ufe0e\ufe0f]/g, "").replaceAll("\\", "/");
  function createAvatarEditor(editor, element, {isEditing, onLayout = () => {}, onPreview}) {
    const aliasError = $(".form-error", editor);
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
      onPreview?.({emoji:emojiInput.value.trim(), iconImage:draftIcon});
    }
    function chooseEmoji(value) {
      if (!isEditing()) return;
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
      if (!file || !isEditing()) return;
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
      onLayout();
    };
    const renderCatalog = () => {
      if (!catalogGroups || catalogPanel.classList.contains("hidden")) return;
      const terms = searchText(catalogSearch.value).trim().split(/\s+/).filter(Boolean);
      const source = catalogGroup.value ? catalogGroups[catalogGroup.value] : Object.values(catalogGroups).flat();
      const matches = source.filter(item => terms.every(term => searchText(item.join(" ")).includes(term)));
      const styles = getComputedStyle(element);
      const bottomPadding = parseFloat(styles.paddingBottom) + parseFloat(styles.borderBottomWidth);
      const controls = (element.matches("dialog") ? element.offsetHeight : editor.offsetTop + editor.offsetHeight + bottomPadding)
        - catalogGrid.offsetHeight;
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
      onLayout();
    };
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
      if (catalogPanel.classList.contains("hidden") || !isEditing()) return;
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
        event.preventDefault();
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
    return {
      get pending() { return !!pendingIconUpload; },
      changes() {
        const emoji = emojiInput.value.trim();
        return emoji !== savedEmoji || draftIcon !== savedIcon ? {emoji, iconImage:draftIcon} : {};
      },
      reset(row, hidden = false) {
        pendingIconUpload = undefined;
        draftIcon = savedIcon = row.iconImage || "";
        emojiInput.value = savedEmoji = draftIcon ? "" : row.emoji || "";
        updateEmojiSelection();
        setCatalogVisible(false);
        emojiEditor.classList.toggle("hidden", hidden);
        aliasError.textContent = "";
      },
      cancel() {
        pendingIconUpload = undefined;
        setCatalogVisible(false);
      },
      resize: renderCatalog,
    };
  }

  function applyWindowUpdate(event) {
    if (Array.isArray(event) || event.reset) { index.clear(); streamIcons.clear(); }
    for (const [key, image] of Object.entries(event.icons || {})) streamIcons.set(key, image);
    for (const id of event.removed || []) index.delete(id);
    for (const patch of Array.isArray(event) ? event : event.updates || []) {
      const row = {...index.get(patch.id), ...patch};
      if ("iconKey" in patch) row.iconImage = streamIcons.get(patch.iconKey) || "";
      index.set(row.id, row);
    }
    const rows = [...index.values()];
    if (!Array.isArray(event)) rows.sort((a, b) => b.started - a.started || b.id.localeCompare(a.id));
    terminalDesk.windowsChanged(rows);
    if (!document.hidden) wtHistory.sync();
  }

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && state) wtHistory.sync();
  });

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

  return {connect, windowSymbol, createAvatarEditor, rows: () => [...index.values()]};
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
  if (serviceInfo) showServiceInfo(serviceInfo);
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
  renderTerminalPolicy();
  $("#project-contact").dataset.tooltip=t("contactAuthorHint");
  $("#project-author").dataset.tooltip=t("authorProfile");
  $("#project-email").dataset.tooltip=t("emailAuthorHint");
  $("#project-version").dataset.tooltip=t("releaseNotes");
  $("#language").value = language;
  $("#help-link").href = language === "en" ? "/help/en" : "/help";
  displaySidebar();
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
  document.body.dataset.page = tab;
  $("#guide-setting").classList.toggle("hidden", !state.onboarding);
  $("#term-previous").classList.toggle("hidden", !state.onboarding);
  $("#system-settings").classList.toggle("hidden",tab!=="settings");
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
  if (!state.taskProtection) notices.push(t("error.upgradeRequired"));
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
  wtHistory.route();
  terminalDesk.route();
  if (tab === "wtHistory" || tab === "terminals" || tab==="settings") {
    hideTooltip();
      return;
  }
  envFilter();
  $("#data-backup").classList.toggle("hidden",tab!=="backups"||!state.taskProtection);
  $("#panel-title").textContent = t(tab);
  $("#panel-caption").textContent = t(`${tab}Description`);
  $("#node-filters").classList.toggle("hidden", tab !== "nodes");
  $("#retry-failed").classList.toggle("hidden", tab !== "nodes");
  const environments = tab === "agentEnvironments";
  $("#agent-register").classList.toggle("hidden", !environments || !state.agentDirectoryPicker);
  $("#agent-discover").classList.toggle("hidden", !environments || !state.onboarding);
  $("#add").classList.toggle("hidden", tab === "backups" || (environments && !state.agentDirectoryPicker));
  setLabel($("#add"), t(environments ? "newAgentEnvironment" : "addNode"));
  $("#search").placeholder = t(environments ? "agentEnvironmentSearch" : tab === "nodes" ? "nodeSearch" : "backupSearch");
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

function matchExitRegion(location) {
  if (typeof location !== "string" || !location) return;
  const text = location.trim().normalize("NFKC").toLowerCase();
  return FLAG_REGION_NAMES.find(([name]) => text.startsWith(name) && /^(?:$|[\s,/|·])/.test(text.slice(name.length)));
}

function exitRegion(location) {
  return matchExitRegion(location)?.[1] || "";
}

function exitFlag(region, label = "") {
  if (!region) return "";
  const description = label ? ` role="img" aria-label="${escapeHtml(label)}"${tooltipAttributes(label)}` : ' aria-hidden="true"';
  return `<span class="test-exit-flag" data-region="${region}"${description}></span>`;
}

function addressFlag(region) {
  return region ? exitFlag(region) : `<span class="unknown-region" role="img" aria-label="${escapeHtml(t("termRegionUnknown"))}">${icon("globe")}</span>`;
}

function fastestSocksRecord(records) {
  const observed = [...records.values()].filter(Boolean);
  const current = observed.filter(record => !testIsStale(record));
  let best = null;
  for (const record of current.length ? current : observed) {
    const probe = record.result?.SOCKS;
    if (!probe?.ok || !probe.ip) continue;
    const ms = probeLatency(probe) ? probe.latencyMs : Infinity;
    if (!best || ms < best.ms || (ms === best.ms && record.at > best.record.at)) best = {record,ms};
  }
  return best?.record;
}

// The legacy location defaults to HTTP, which can have a different exit.
function socksLocation(result) {
  const ip = result.SOCKS.ip;
  return result.locations?.[ip]?.location ||
    ((!result.HTTP?.ip || result.HTTP.ip === ip) && result.location) || "";
}

function fastestSocks(records) {
  const best = fastestSocksRecord(records);
  if (!best) return {region:headingExitRegion(records)?.code || ""};
  const probe = best.result.SOCKS;
  const location = socksLocation(best.result) || [...records.values()]
    .filter(record => record?.result?.SOCKS?.ok && record.result.SOCKS.ip === probe.ip &&
      testIsStale(record) === testIsStale(best))
    .sort((a,b) => b.at - a.at).map(record => socksLocation(record.result)).find(Boolean) || "";
  const [place, ...carriers] = location.trim().split(/\s{2,}|\s+[/·|]\s+/);
  const [country,region = ""] = matchExitRegion(place) || [];
  // The compact session row has a flag for the country. Preserve multi-word city names.
  const area = country ? place.normalize("NFKC").slice(country.length).replace(/^[\s,/|·]+/, "") : place;
  const city = /^(?:\p{Script=Han}+\s+)+\p{Script=Han}+$/u.test(area) ? area.split(/\s+/).at(-1) : area;
  return {region, place, city, carrier:carriers.join(" "), latency:probeLatency(probe),
    stale:testIsStale(best)};
}

function nodeNetwork(node) {
  if (!node) return {};
  const key = node.addressKey || node.host;
  const ids = new Set(state.nodes.filter(item => (item.addressKey || item.host) === key).map(item => item.id));
  return fastestSocks(state.entries.filter(entry => ids.has(entry.nodeId)).map(entry => readTestResult(entry.id)));
}

function nodeMetrics(info, place = info?.place) {
  if (!info || !(place || info.latency || info.carrier)) return "";
  const pieces = [
    info.stale && `<span class="metric-old">${t("previousTest")}</span>`,
    info.latency && `<span class="metric-latency">${escapeHtml(info.latency)}</span>`,
    place && `<span class="metric-place">${escapeHtml(place)}</span>`,
    info.carrier && `<span class="metric-carrier">${escapeHtml(info.carrier)}</span>`,
  ];
  return `<span class="node-metrics${info.stale ? " stale" : ""}">${pieces.filter(Boolean).join("")}</span>`;
}

function nodeAddressHtml(node, address) {
  const info = nodeNetwork(node);
  return addressFlag(info.region) + escapeHtml(address) + nodeMetrics(info);
}

function markNodeAddress(element, node) {
  const text = element.textContent;
  const at = text.indexOf(node.host);
  if (at < 0) return;
  const host = text.slice(at).startsWith(nodeAddress(node)) ? nodeAddress(node) : node.host;
  element.innerHTML = escapeHtml(text.slice(0, at)) + nodeAddressHtml(node,host) + escapeHtml(text.slice(at + host.length));
  $$(".test-exit-flag", element).forEach(positionExitFlag);
}

function showNodeAddress(element, node) {
  element.textContent = node.host;
  markNodeAddress(element, node);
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
      const country = exitRegion(result.locations?.[ip]?.location || ((!result.HTTP?.ip || result.HTTP.ip === ip) && result.location));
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

function renderEntryRows(node, entry, variants, allocation, record, identity) {
  const origin = variants.total > 1 ? `<small>${nodeAddressHtml(node,nodeAddress(node))}</small>` : "";
  const ports = entry ? entryPorts(entry,record) : "";
  return `<tr class="${identity ? "node-row " : ""}${entry ? "node-entry" : ""}">${identity}
    <td class="entry-endpoints" data-column="${escapeHtml(t("localAddressColumn"))}">${origin}${ports}${portAllocation(node,entry,allocation)}</td>
    ${variants.first ? '<td class="node-usage" rowspan="'+variants.count+'">'+usageMarkup("node:"+node.id,variants.ready)+'</td>' : ""}
  </tr>`;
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

function renderTest(entry, record, showPort) {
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
    const flag = addressFlag(region);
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
  const info = fastestSocks(records);
  const flag = region && region.code === info.region
    ? exitFlag(region.code, region.stale ? `${t("previousTest")} · ${regionLabel}` : regionLabel)
    : addressFlag(info.region);
  const status = !node ? "" : activeNodeTests.has(node.id)
    ? `<span class="node-test-pending" role="status">${t("testing")}</span>`
    : renderLastTest(entries, records);
  return `<div class="node-heading"><div class="node-heading-main">${badge}<div class="node-address-line">${flag}<span class="${number ? "address" : "node-variant-address"}"${tooltipAttributes(address, true)}>${escapeHtml(address)}</span>${node ? renderNodeControls(node, entries) : ""}</div></div>${status}${number && info.latency ? nodeMetrics({latency:info.latency,stale:info.stale}) : ""}</div>`;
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
    return {host, variants, number: groups.size - index, entries, records, entryStatuses, status, regions};
  });
}

function matchingNodeGroups(groups, query) {
  const words = query ? query.split(/\s+/) : [];
  return groups.filter(({host, variants, records, status, regions}) => {
    if (nodeFilters.region && !regions.has(nodeFilters.region)) return false;
    if (nodeFilters.status && status !== nodeFilters.status) return false;
    if (!words.length) return true;
    const searchable = variants.flatMap(({node, entries}) => {
      const terms = [nodeAddress(node), host, node.username, node.id, node.note];
      for (const entry of entries) {
        const bind = entry.localHost || "127.0.0.1";
        terms.push(hostPort(bind, entry.socksPort), "SOCKS5");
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
  return groups.map(({host, variants, number, entries, records}) => {
    const rows = variants.flatMap(({node, entries}) => {
      if (!entries.length) return [{node, entry: null, allocation: "pair"}];
      const hasTerminal = entries.some(entry => entry.kind === "terminal");
      const canReuse = entries.some(canReuseSocks);
      return entries.map((entry, index) => ({
        node, entry, allocation: hasTerminal ? "" : canReuseSocks(entry) ? "http" : !canReuse && index === 0 ? "pair" : "",
      }));
    });
    const rowCount = rows.length;
    const oneNode = variants.length === 1 ? variants[0].node : null;
    const region = headingExitRegion(records);
    const best = fastestSocksRecord(records);
    // Keep individual pass/fail indicators on the ports. Show one exit summary per host.
    const results = list => {
      const visible = best ? list.filter(entry => records.get(entry.id) === best) : list;
      return `<div aria-live="polite" class="node-tests">${visible.map(entry =>
        renderTest(entry, records.get(entry.id), entries.length > 1)).join("")}</div>`;
    };
    const identity = `<th class="node-identity" rowspan="${rowCount}" scope="rowgroup">
      ${nodeHeading(host, oneNode, entries, records, String(number).padStart(2, "0"), region, groups.length > 1)}
      ${oneNode ? results(entries) + renderNodeNote(oneNode) : variants.map(({node, entries}) => `<div class="node-variant">
        ${nodeHeading(nodeAddress(node), node, entries, records)}
        ${results(entries)}
        ${renderNodeNote(node)}
      </div>`).join("")}
    </th>`;
    return `<tbody class="node-group" data-node-host="${escapeHtml(host)}">${rows.map(({node, entry, allocation}, i) =>
      renderEntryRows(node, entry, {
        total:variants.length, first:i === 0 || rows[i-1].node.id !== node.id,
        count:rows.filter(r=>r.node.id===node.id).length,
        ready:rows.some(r=>r.node.id===node.id && r.entry?.launchKey)
      }, allocation, records.get(entry?.id), i === 0 ? identity : "")).join("")}</tbody>`;
  });
}

function renderTable() {
  if (tab === "wtHistory") return;
  hideTooltip();
  const orderActions = $("#node-order-actions");
  if (orderActions.matches(":popover-open")) orderActions.hidePopover();
  const query = $("#search").value.trim().toLowerCase();
  let headers, rows;
  if (tab === "nodes") {
    headers = ["remoteNode", "localAddressColumn","usageColumn"];
    const groups = nodeGroups();
    const visible = matchingNodeGroups(groups, query);
    renderNodeFilters(groups, visible);
    rows = nodeRows(visible);
  } else if (tab === "agentEnvironments") {
    headers = ["agentEnvironment", "environmentDirectory","usageColumn", "actions"];
    rows = environmentRows(query);
  } else {
    const backups = filterBackups(query);
    headers = ["backupTime", "backupAction", "backupId", "actions"];
    rows = backups.slice(0,backupLimit).map(backup => `<tr><td>${escapeHtml(backup.created.split(".")[0].replace("T", " "))}</td><td>${t(`operation.${backup.label}`)}</td><td class="script-name">${escapeHtml(backup.id)}</td><td><div class="actions">${button("restore", backup.id, "restore")}</div></td></tr>`);
  }
  $("#result-count").textContent = t("resultCount", {count: tab==="backups"?filterBackups(query).length:rows.length});
  if(tab!=="backups") $("#backup-more").classList.add("hidden");
  const groups = tab === "nodes";
  const body = groups ? rows.join("") : `<tbody>${rows.join("")}</tbody>`;
  const empty = tab === "agentEnvironments" && !state.agentEnvironments ? "agentEnvironmentRestart" :
    groups && (query || nodeFilters.region || nodeFilters.status) ? "nodeNoMatches" : "empty";
  const table = $("#table-container");
  table.innerHTML = rows.length ? `<table class="${groups ? "node-table" : tab === "agentEnvironments" ? "environment-table" : ""}"><thead><tr>${headers.map(h => `<th scope="col">${t(h)}</th>`).join("")}</tr></thead>${body}</table>` : `<div class="empty">${t(empty)}</div>`;
  $$(".test-exit-flag", table).forEach(positionExitFlag);
  updateUsage();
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

function environmentRows(query) {
  return (state.agentEnvironments || []).filter(environment => {
    if($("#env-vendor").value && $("#env-vendor").value!==environment.agent)return false;
    const terms = [environmentName(environment), AGENT_NAMES[environment.agent], environmentDirectory(environment), environment.note];
    return terms.join(" ").toLowerCase().includes(query);
  }).map(environment => {
    const {id, agent, home, available, note} = environment;
    const directoryExists = environment.directoryExists ?? (home ? available : null);
    const remove = home ? button("env-remove", id, "removeEnvironmentRecord", {danger: true}) : "";
    const noteAction = state.agentEnvironmentNotes ? button("env-note", id, note ? "editNodeNote" : "addNodeNote", {iconOnly: true}) : "";
    return `<tr class="environment-row">
      <td><div class="environment-heading">${environmentLink(environment)}${noteAction}</div><small>${AGENT_NAMES[agent]}</small>${note ? `<div class="environment-note">${escapeHtml(note)}</div>` : ""}</td>
      <td><span class="script-name env-path" tabindex="0"${tooltipAttributes(environmentDirectory(environment))}>${escapeHtml(environmentDirectory(environment))}</span>${directoryExists === false ? '<small class="warn">'+t("environmentFolderMissing")+'</small>'+(home?button("env-locate",id,"relocate"):"") : ""}</td>
      <td>${usageMarkup("env:"+id,available)}</td>
      <td><div class="row-actions environment-actions">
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
  showNodeAddress($("#entry-target-address"), node);
  const variant = $("#entry-target-variant");
  variant.textContent = t("entryTargetVariant", {port: node.port, id: node.id});
  variant.classList.toggle("hidden", !state.nodes.some(item => item.id !== node.id && item.addressKey === node.addressKey));
  $("#entry-error").textContent = "";
  form.elements.id.value = id;
  form.elements.socksPort.value = entry.socksPort;
  form.elements.httpPort.value = entry.httpPort ?? "";
  showField("#entry-socks-field", protocol === "socks");
  showField("#entry-http-field", protocol === "http");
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
  const sidebar = $("#terminal-policy"), button = $("#check-policy"), badge = $("#policy-status");
  const blocked = !!terminalPolicy?.blocked;
  const action = blocked ? (terminalPolicy.confirmation ? "terminalPolicyRepairAvailable" : "policyGuidance")
    : policyUnavailable ? "policyRetry" : "repairTerminalPolicy";
  badge.dataset.state = blocked || policyUnavailable ? "warning" : terminalPolicy ? "ok" : "checking";
  badge.dataset.icon = {warning:"alert", ok:"check", checking:"clock"}[badge.dataset.state];
  setLabel(badge, t(blocked ? "policyLimited" : terminalPolicy ? "policyOK" :
    policyUnavailable ? "policyUnavailable" : "policyChecking"));
  sidebar.classList.toggle("hidden", !blocked);
  sidebar.classList.toggle("policy-warning", blocked);
  sidebar.dataset.tooltip = [t("terminalPolicyBlocked"), t(action), t("terminalPolicyPurpose")].join(" · ");
  button.dataset.tooltip = t("terminalPolicyPurpose");
  setLabel(button, t(action));
}

async function refreshTerminalPolicy() {
  const check = ++policyCheck;
  try {
    const status = await request("terminal-script-policy", {});
    if (check === policyCheck) {
      terminalPolicy = status;
      policyUnavailable = false;
    }
    return status;
  } catch (error) {
    if (check === policyCheck) {
      terminalPolicy = null;
      policyUnavailable = true;
    }
    throw error;
  } finally {
    if (check === policyCheck) renderTerminalPolicy();
  }
}

function policyReport(status) {
  const {blocked, groupManaged, policy, changePolicy, unblock, account} = status;
  const signed = policy === "AllSigned";
  const reason = !blocked ? "policyClear" : signed ? "policySigned" :
    policy === "Restricted" ? "policyRestricted" : "policyDownload";
  const impact = [];
  if (changePolicy) impact.push(t("terminalPolicyChange", {account}));
  if (unblock.length) impact.push(t("terminalPolicyUnblock"));
  const repairable = blocked && !groupManaged && !signed && !!status.confirmation && impact.length > 0;
  const next = !blocked ? "policyTroubleshoot" : groupManaged ? "terminalPolicyManaged" :
    signed ? "terminalPolicyNeedsSignature" : repairable ? "policyTrust" : "terminalPolicyNoChanges";
  const changes = repairable ? `
    <h3>${escapeHtml(t("policyImpact"))}</h3>
    ${impact.map(line => `<p>${escapeHtml(line)}</p>`).join("")}
    ${unblock.length ? `<ul>${unblock.map(file => `<li><code>${escapeHtml(file)}</code></li>`).join("")}</ul>` : ""}` : "";
  const details = `<div class="policy-report" data-state="${blocked ? "warning" : "ok"}">
    <p class="policy-result">${icon(blocked ? "alert" : "check")}<span>${escapeHtml(t(reason))}</span></p>
    ${changes}
    <p>${escapeHtml(t(next))}</p>
    <details><summary>${escapeHtml(t("policyDetails"))}</summary>
      <dl><dt>${escapeHtml(t("policyAccount"))}</dt><dd>${escapeHtml(account)}</dd>
      <dt>${escapeHtml(t("policyRule"))}</dt><dd>${escapeHtml(policy)}</dd></dl>
    </details>
  </div>`;
  return {repairable, details};
}

async function checkPolicy() {
  let status;
  try {
    status = await withBusy(refreshTerminalPolicy);
  } catch (error) {
    const info = error.code && error.code !== "internal_error" ? errorText(error) : error.detail;
    openAction(t("policyUnavailable"), [t("policyCheckFailed"), info].filter(Boolean).join("\n\n"), null);
    return;
  }
  const {repairable, details} = policyReport(status);
  const repair = async () => {
    try {
      await request("terminal-script-policy", {confirm: status.confirmation});
      const verified = await refreshTerminalPolicy();
      if (verified.blocked) throw Object.assign(new Error(), {code: "terminal_policy_repair_incomplete"});
      toast(t("terminalPolicyRepaired"));
    } catch (error) {
      // A changed policy or a partial repair invalidates the old confirmation.
      actionHandler = null;
      $("#action-confirm").classList.add("hidden");
      setLabel($("#action-cancel"), t("close"));
      $("#action-title").textContent = t("policyReviewAgain");
      $("#action-detail").textContent = t("policyRetryHint");
      throw error;
    }
  };
  const title = !status.blocked ? "policyPassTitle" : repairable ? "policyFixTitle" : "policyAdminTitle";
  openAction(t(title), "", repairable ? repair : null, false, "confirmTerminalPolicyRepair");
  $("#action-detail").innerHTML = details;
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
  $("#browser-alert").classList.toggle("hidden", !active);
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

async function saved(action, payload, quiet = false) {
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
          .sort((first, second) => second.created.localeCompare(first.created));
        renderTable();
      } else if (state.revision !== result.revision) {
        await refresh({includeBrowser: false});
      }
    }
    if (!quiet) toast(t(result.backup ? "noteSaved" : "noteUnchanged"));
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

async function saveEnvironmentNote(payload, quiet = false) {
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
  if (!quiet) toast(t(result.changed ? "noteSaved" : "noteUnchanged"));
}

async function handleTableAction(action, id) {
  if (action.startsWith("env-")) {
    const environment = state.agentEnvironments.find(item => item.id === id);
    if (action === "env-note") return openNoteEditor(environment, "environment", environmentName(environment), environmentDirectory(environment));
    if (action === "env-locate") return relocate(environment);
    if (action === "env-edit") return openEnvironment(environment);
    if (action === "env-open") return withBusy(() => request("agent-environment", {operation: "open", id}));
    if (action === "env-remove") {
      const details = [t("removeEnvironmentConfirm", {name: environmentName(environment)}), environment.home, t("keepEnvironmentFiles")+impact("env:"+id)];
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
    openNoteEditor(node, "node", nodeAddress(node));
    return markNodeAddress($("#note-target"),node);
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
    markNodeAddress($("#action-description"),node);
    return;
  }
  if (action === "edit-socks" || action === "edit-http") return openEntry(id, action.slice("edit-".length));
  if (action === "node-delete") {
    const node = state.nodes.find(n => n.id === id);
    openAction(t("deleteNode"), t("deleteNodeConfirm", {ip: node.host, count: node.entries.length})+impact("node:"+id), () => saved("delete-node", {id}), true);
    markNodeAddress($("#action-description"),node);
  }
  if (action === "entry-delete") {
    const entry = state.entries.find(e => e.id === id);
    openAction(t("deleteEntry"), t("deleteEntryConfirm", {port: entry.socksPort}), async () => {
      await saved("delete-entry", {id});
      $("#entry-dialog").close();
    }, true);
  }
  if (action === "restore") return restorePreview(id);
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

function renderScriptAppButtons() {
  wtHistory.refreshLogos();
  for (const control of $$("[data-script-app]")) {
    const field = control.dataset.scriptApp;
    const image = state.scriptAppIcons?.[field] || (field === "editor" ? state.scriptEditorIcon : "");
    setLabel(control, t(control.dataset.i18n), image);
    const path = state.scriptAppPaths?.[field];
    if(field==="terminal")$("#wt-app-path").textContent=path||"wt.exe";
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
  const flag = addressFlag(exitRegion(result.location));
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
  $("#terminal-policy").addEventListener("click", checkPolicy);
  $("#check-policy").addEventListener("click", checkPolicy);
  $("#stop-workbench").addEventListener("click", () => openAction(t("stopWorkbench"),t("stopWorkbenchConfirm")+"\n"+t("serviceHint"),()=>whenIdle("stop-workbench"),true,"stopWorkbench"));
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
    await refresh();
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
      await withBusy(async () => {
        await request("agent-environment", {operation, ...payload});
        await refresh();
      });
      $("#environment-dialog").close();
      toast(t("environmentSaved"));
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
  $("#apply").addEventListener("click", () => openAction(t("apply"),t("applyConfirm")+"\n"+t("serviceHint"),()=>whenIdle("apply")));
  if (state?.onboarding) setupGuide.init();
  else if (state?.needsSetup) openUpstream();
}

document.addEventListener("DOMContentLoaded", initialize);

// Cross-page shortcuts use stable IDs, not labels or exported filenames.
function usageMarkup(key, enabled) {
  return '<div class="usage" data-usage="'+escapeHtml(key)+'"><button type="button" class="text-button usage-count"></button>'+
    (enabled?'<button class="icon-button" data-create '+tooltipAttributes(t("termNew"))+' aria-label="'+escapeHtml(t("termNew"))+'">'+icon("plus")+'</button>':"")+'</div>';
}
function updateUsage() {
  if (!state) return;
  for (const cell of $$(".usage")) {
    const rows=terminalDesk.related(cell.dataset.usage);
    const live=rows.filter(r=>!r.closed).length;
    const counter=$(".usage-count",cell);
    counter.disabled=!rows.length;
    const label=rows.length?t("termUsage",{live,closed:rows.length-live}):t("unused");
    if(counter.textContent!==label) counter.textContent=label;
    counter.classList.toggle("has-live",!!live);
  }
  if(tab==="agentEnvironments") {
    const envs=state.agentEnvironments;
    $("#panel-caption").textContent=t("profileCount",{all:envs.length,usable:envs.filter(e=>e.available).length});
  }
}
function impact(key) {
  const rows=terminalDesk.related(key);
  return rows.length ? "\n\n"+t("affected",{count:rows.length})+"\n"+rows.map(r=>
    (r.closed?t("wtClosed"):t("termLive"))+" · "+(r.alias || r.title || r.agent || r.id.slice(0,8))).join("\n"):"";
}
function envFilter() {
  const vendor=$("#env-vendor");
  vendor.classList.toggle("hidden",tab!=="agentEnvironments");
  if (tab!=="agentEnvironments") return;
  const id=vendor.value || sessionStorage.getItem("profile-vendor") || "";
  Array.from(vendor.options).forEach(o=>o.remove());
  vendor.append(new Option(t("wtAllAgents"),""));
  for(const agent of new Set(state.agentEnvironments.map(e=>e.agent))) {
    const opt=new Option(AGENT_NAMES[agent]||agent,agent);
    if (supportsOptionGraphics(vendor)) setOptionGraphic(opt,agentLogo(agent),"");
    vendor.append(opt);
  }
  vendor.setAttribute("aria-label",t("wtAllAgents"));
  vendor.value=id;
  if(vendor.selectedIndex<0)vendor.value="";
}
function goSettings() {
  if(tab!=="settings") { history.pushState(null,"",TAB_HASHES.settings); navigateToLocation(); }
}
let queuedJob;
async function whenIdle(action) {
  if(!state.taskProtection)throw Object.assign(new Error(),{code:"upgradeRequired"});
  if(queuedJob)throw Object.assign(new Error(),{code:"alreadyWaiting"});
  const revision=state.revision;
  const bar=$("#restart-queue");
  const job=queuedJob={};
  function cancel(){
    if(job!==queuedJob)return;
    clearTimeout(job.timer); queuedJob=null;bar.classList.add("hidden");
  }
  $("button",bar).onclick=cancel;
  async function run() {
    if(job!==queuedJob)return;
    try {
      const status=await request("task-status",{});
      if(job!==queuedJob)return;
      if(status.waiting.length) {
        $("span",bar).textContent=t("waitingTasks",{count:status.waiting.length})+" · "+
          status.waiting.map(r=>r.label+" ("+t("phase."+r.phase)+")").join("、");
        bar.classList.remove("hidden");
        job.timer=setTimeout(run,3500);return;
      }
      if(state.revision!==revision && action==="apply")throw Object.assign(new Error(),{code:"staleOperation"});
      $("button",bar).disabled=true;
      $("span",bar).textContent=t("executingAction");
      bar.classList.remove("hidden");
      const data=await request(action,{revision});
      cancel();
      if(action==="apply"){ await refresh();toast(t("applied")); }
      else {workbenchStopped=true; taskbarStatus.disconnected(); workbenchConnection("workbenchStopped");}
    } catch(e) {
      if(job!==queuedJob)return;
      if(e.code==="tasks_running") {
        $("span",bar).textContent=errorText(e);bar.classList.remove("hidden");
        job.timer=setTimeout(run,2500);return;
      }
      cancel();toast(errorText(e),true);
    } finally { if(!queuedJob || queuedJob===job)$("button",bar).disabled=false; }
  }
  await run();
}
let backupLimit=30, backupQuery="", indexingBackups=false;
const backupTerms = new Map();
async function indexBackups() {
  if (indexingBackups || !state.taskProtection) return;
  const ids=state.backups.map(b=>b.id).filter(id=>!id.startsWith("desk-")&&!backupTerms.has(id));
  if (!ids.length) return;
  indexingBackups=true;
  try {
    while(ids.length && tab==="backups" && backupQuery) {
      const data=await request("workbench-data",{operation:"index",ids:ids.splice(0,30)});
      for (const [id,text] of Object.entries(data.index)) backupTerms.set(id,text);
      if(tab==="backups" && backupQuery) renderTable();
    }
  } catch (error) {
    if (tab==="backups") toast(errorText(error),true);
  } finally { indexingBackups=false; }
}
function filterBackups(query) {
  if(query!==backupQuery){backupQuery=query;backupLimit=30;}
  if (query) indexBackups();
  const rows=state.backups.filter(b=>[b.id,b.label,b.created.replace("T"," "),t("operation."+b.label),backupTerms.get(b.id)]
      .join(" ").toLowerCase().includes(query));
  $("#backup-more").classList.toggle("hidden",backupLimit>=rows.length);
  return rows;
}
async function restorePreview(id) {
  if(!state.taskProtection) throw Object.assign(new Error(),{code:"upgradeRequired"});
  const revision=state.revision;
  const data=await withBusy(()=>request("workbench-data",{operation:"preview",backup:id}));
  if(tab!=="backups")return;
  const work=id.startsWith("desk-");
  const plan=work ? [t("dataScope"),t("dataPreview",data),t("closedRestore")] :
    [t("restoreConfirm",{backup:id}), ...["added","removed","changed"].filter(k=>data[k].length).map(k=>t("delta."+k)+"\n"+data[k].join("\n")),
     data.core?t("coreChanged"):"",data.upstream?t("upstreamChanged"):"",t("proxyOnly")];
  openAction(t("restore"),plan.filter(Boolean).join("\n\n"),async()=>{
    if(work){
      await request("workbench-data",{operation:"restore",revision,backup:id,hashes:data.hashes});
      location.reload();
    } else {
      const result=await request("restore",{backup:id,revision});
      await refresh();toast(t("restoreSuccess",{backup:result.backup}));
    }
  },true,"restore");
}
async function relocate(environment) {
  const revision=state.revision;
  const picked=await withBusy(()=>request("agent-environment",{operation:"pick-folder",mode:"register",language}));
  if(!picked.path)return;
  const checked=await withBusy(()=>request("agent-environment",{operation:"inspect",source:"directory",path:picked.path,revision}));
  if(checked.agent!==environment.agent)throw Object.assign(new Error(),{code:"environment_directory_changed"});
  openAction(t("relocate"),environmentName(environment)+"\n"+environment.home+"\n→ "+checked.home+
    "\n\n"+t("relocateWarning")+impact("env:"+environment.id),async()=>{
      await request("agent-environment",{operation:"relocate",id:environment.id,path:picked.path,expectedHome:checked.home,revision});
      await refresh();toast(t("relocated"));
  },false,"relocate");
}
$("#browser-alert").onclick=goSettings;
$("#env-vendor").onchange=e=>{sessionStorage.setItem("profile-vendor",e.target.value);renderTable();};
$("#data-backup").onclick=()=>openAction(t("dataBackup"),t("dataScope")+"\n\n"+t("dataPath"),async()=>{
  await request("workbench-data",{operation:"snapshot"});await refresh();toast(t("snapshotCreated"));
});
$("#table-container").addEventListener("click",e=>{
  const cell=e.target.closest(".usage");
  if(cell && e.target.closest("button")) terminalDesk.fromResource(cell.dataset.usage,!!e.target.closest("[data-create]"));
});
function showOlder() {if(tab==="backups"){backupLimit+=30; renderTable();}}
$("#backup-more").onclick=showOlder;
new IntersectionObserver(entries=>{
  if(entries.some(e=>e.isIntersecting)&&tab==="backups")showOlder();
},{rootMargin:"120px"}).observe($("#backup-more"));
