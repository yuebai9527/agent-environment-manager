"use strict";

const wtHistory = (() => {
  const panel = $("#wt-history"), list = $("#wt-results"), query = $("#wt-query"), mode = $("#wt-mode");
  const heading = $(".wt-history-header"), note = $("#wt-history-note"), viewer = $("#wt-viewer");
  const stage = $(".wt-image-stage"), photo = $("img", stage);
  const action = name => $('[data-history="' + name + '"]', panel);
  const view = name => $('[data-view="' + name + '"]', viewer);
  const call = (operation, props = {}, signal, binary) => request("window-messages", {operation, ...props}, signal, binary);
  function historyRows() {
    const windows = new Map(scriptWindows.rows().map(entry => [entry.id,entry]));
    for (const entry of terminalDesk.historyRows()) windows.set(entry.id, entry);
    // Early WT records only stored a launcher path. Recover the display
    // logo from its mapping, without using filenames to bind transcripts.
    for (const [id, entry] of windows) {
      if (entry.agent || !entry.file) continue;
      const key = scriptWindowKey(entry.file);
      const mapped = state?.entries?.flatMap(e => Object.entries(e.agentScriptAgents || {}))
        .find(([path]) => scriptWindowKey(path) === key)?.[1];
      const agent = mapped || key.match(/-(codex|claude|gemini|antigravity)(?:[-.]|$)/i)?.[1]?.toLowerCase();
      if (agent) windows.set(id, {...entry, agent});
    }
    return [...windows.values()];
  }
  const row = id => historyRows().find(entry => entry.id === id);
  const chronological = (a,b) => (a?.created || 0) - (b?.created || 0) || (a?.id || 0) - (b?.id || 0);
  const visible = () => !panel.classList.contains("hidden");
  const nameOf = entry => [entry?.alias || entry?.label, entry?.title].filter(Boolean).join(" · ");
  let viewTab;
  const key = type => "wt-history-" + type + ":" + state.configPath +
    (type === "view" && viewTab !== "nodes" ? ":" + viewTab : "");
  const detail = $("#wt-detail"), scopeSelect = $("#wt-window"), agent = $("#wt-agent"), period = $("#wt-period");
  const content = $(".wt-content", panel), counts = $("#wt-counts");
  let page = false, scope = "", pinned = false, stamp, restored, pending, debounce, entries = [], knownWindows = [];
  let images = [], current, loadingPhoto, scale, dx, dy, deferredRefresh, anchor, drag, located;
  let selected = 0, more = false, loading = false, syncRequested = false, resume, galleryTop = 0;
  let searchTerms = [];
  const expanded = new Set();
  const unread = new Set();
  const gallery = () => mode.value === "images";
  const atBottom = () => list.scrollHeight - list.scrollTop - list.clientHeight <= 12;
  const analysis = () => page && !threaded;
  let threaded = false, compact = false, conversations = [], conversationStamp, requestNumber = 0;
  let draftImages, seenKey, seenTimer;
  const findChat = $("#wt-find-chat"), chatList = $("#wt-chat-list");
  const logoSlot = id => '<span class="wt-logo" aria-hidden="true" data-wt-logo="' + escapeHtml(id) + '"></span>';
  const chat = createWtChat({
    call, row, nameOf, logoSlot,
    preview(id, paths, path) {
      draftImages = paths.map((path, i) => ({window:id, path, id:"draft"+i, draft:true}));
      showImage(paths.indexOf(path));
    },
    pinBottom(change) {
      const bottom = atBottom();
      change();
      if (bottom) list.scrollTop = list.scrollHeight;
    },
    sent(id, result) {
      if (!visible()) return;
      if (threaded) fetchConversations();
      if (scope !== id || analysis()) return;
      if (result.status === "sent" && (query.value || mode.value !== "all" || located)) {
        query.value = "";
        mode.value = "all";
        filter();
      } else {
        if (result.status === "sent") list.scrollTop = list.scrollHeight;
        load(true);
      }
    },
    redraw() { if (visible()) header(); }
  });
  function conversationRows() {
    const all = new Map(historyRows().map(r => [r.id,{...r}]));
    for (const item of conversations) {
      const entry = all.get(item.window) || {id:item.window, title:item.title, alias:item.label, closed:true};
      entry.preview = item;
      entry.agent ||= item.agent;
      all.set(entry.id, entry);
    }
    return [...all.values()].sort((a,b) => chronological(b.preview,a.preview));
  }
  function statusTag(entry) {
    return '<span class="wt-presence' + (entry.closed ? ' offline' : '') + '">' +
      t(entry.closed ? "wtClosed" : "wtOnline") + '</span>';
  }
  function drawConversations() {
    if (!threaded) return;
    const terms = findChat.value.trim().toLowerCase().split(/\s+/);
    const markup = conversationRows().map(entry => {
      const name = entry.alias || entry.title || entry.id.slice(0,8);
      const item = entry.preview;
      const line = item ? (item.answer || t("wtMe") + " · " + item.snippet).replace(/(^|\n)[#>\s]+/g," ").replace(/[*`]/g,"").replace(/\s+/g," ").trim() : t("wtStart");
      const search = [name, entry.title, entry.cwd, entry.agentCwd, AGENT_NAMES[entry.agent],line].join(" ").toLowerCase();
      if (!terms.every(term => search.includes(term))) return "";
      const date = item?.replied || item?.created;
      const when = !date ? "" : dayOf(date) === dayOf(Date.now()) ? shortTime(date).slice(-5) :
        new Date(date).toLocaleDateString(language === "zh" ? "zh-CN" : "en-GB", {month:"2-digit",day:"2-digit"});
      return '<button type="button" class="wt-conversation" data-thread="' + entry.id +
        '" aria-current="' + (entry.id === scope) + '"' + tooltipAttributes(nameOf(entry)) + '>' +
        '<span class="wt-avatar' + (entry.closed ? ' offline' : '') + '">' + logoSlot(entry.id) +
        '<span class="sr-only">' + t(entry.closed ? "wtClosed" : "wtOnline") + '</span></span>' +
        '<strong>' + agentLogo(entry.agent) + '<span>' + escapeHtml(name) + '</span></strong><time>' +
        escapeHtml(when) + '</time><small>' + (entry.draft ? '<b>' + t("wtDraftTag") + '</b> ' : '') +
        escapeHtml(line) + '</small>' + (hasWindowReply(entry) ? '<b class="wt-unread">' +
          Math.min(99,item?.unread || 1) + '</b>' : '') + '</button>';
    }).join("") || '<p class="wt-empty">' + t("wtNoMatches") + '</p>';
    if (chatList._markup === markup) return refreshLogos();
    const focus = document.activeElement?.dataset.thread;
    chatList._markup = markup;
    chatList.innerHTML = markup;
    if (focus) $('[data-thread="' + focus + '"]', chatList)?.focus({preventScroll:true});
    refreshLogos();
  }
  async function fetchConversations() {
    const serial = ++requestNumber;
    try {
      const result = await call("conversations");
      if (!visible() || !threaded || serial !== requestNumber) return;
      conversations = result.items;
      if (!scope && conversationRows().length) chooseThread(conversationRows()[0].id);
      else drawConversations();
    } catch (error) { if (threaded) note.textContent = errorText(error); }
  }
  function layout(threads) {
    threaded = page && threads;
    panel.classList.toggle("wt-threaded", threaded);
    panel.classList.toggle("wt-chat-mode", !analysis() && !compact);
    action("threads").setAttribute("aria-pressed", String(threaded));
    action("analysis").setAttribute("aria-pressed", String(analysis()));
    action("density").innerHTML = icon(compact ? "chat" : "rows") +
      escapeHtml(t(compact ? "wtChatMode" : "wtCompactMode"));
    findChat.setAttribute("aria-label", t("wtFindChat"));
    if (page) {
      try { sessionStorage.setItem(key("analysis"), JSON.stringify(!threaded)); } catch {}
    }
  }
  function chooseThread(id, reset = false) {
    if (!id) return;
    remember();
    layout(true);
    const saved = !reset && savedView("reading-" + id);
    restore(saved || {scope:id});
    remember();
    if (page) {
      drawConversations();
      $('[aria-current="true"]', chatList)?.scrollIntoView({block:"nearest"});
    }
  }
  function conversationHeader(current) {
    const fallback = conversations.find(r => r.window === scope);
    const entry = current || {closed:true, agent:fallback?.agent, title:nameOf(fallback) || nameOf(entries[0])};
    const info = agentLogo(entry.agent) + statusTag(entry);
    const top = $("#wt-chat-header"), popup = $("#wt-popup-state");
    const name = nameOf(entry) || t("wtThreads");
    const markup = threaded && scope ? logoSlot(scope) + '<strong' + tooltipAttributes(name) + '>' +
      escapeHtml(name) + '</strong>' + info + (entry.runtime ?
        '<button type="button" class="wt-visit-terminal">' + icon("terminal") + escapeHtml(t("termResume")) + '</button>' : "") : "";
    if (top._markup !== markup) { top._markup = markup; top.innerHTML = markup; }
    if (popup._markup !== info) { popup._markup = info; popup.innerHTML = info; }
    chat.bind(analysis() || (entry.runtime && !state.taskProtection) ? "" : scope);
    chat.replies(entries);
  }
  // Only an explicit visit dismisses the persistent completion indicator.
  // Restoring a tab or leaving a chat open should not hide a new reply.
  $("#wt-chat-header").addEventListener("click", event => {
    if (event.target.closest(".wt-visit-terminal")) terminalDesk.visit(row(scope)?.runtime);
  });
  function visitReply(id) {
    const r = row(id);
    if (!r || !hasWindowReply(r)) return;
    if (r.runtime) return terminalDesk.acknowledge(r.runtime);
    call("read", {window:r.id, at:r.replyAt, workAt:r.workAt}).catch(error => toast(errorText(error), true));
  }
  function acknowledge() {
    const r = row(scope);
    if (!visible() || analysis() || !r?.unreadReply || !r.replyAt || !document.hasFocus() ||
        !atBottom() || mode.value !== "all" || query.value || located || loading || viewer.open) return;
    const key = r.id + "/" + r.replyAt;
    if (key === seenKey || !entries.length) return;
    seenKey = key;
    clearTimeout(seenTimer);
    seenTimer = setTimeout(() => {
      if (visible() && !analysis() && r.id === scope && atBottom() && document.hasFocus() &&
          !query.value && mode.value === "all" && !viewer.open && !located && !loading)
        call("read", {window:r.id, at:r.replyAt}).catch(() => { seenKey = null; });
      else seenKey = null;
    }, 550);
  }
  window.addEventListener("focus", acknowledge);
  chatList.addEventListener("click", event => {
    const id = event.target.closest("[data-thread]")?.dataset.thread;
    if (id && id !== scope) chooseThread(id);
    if (id) visitReply(id);
    if (id && !row(id)?.closed && (!row(id)?.runtime || state.taskProtection)) $("#wt-text").focus({preventScroll:true});
  });
  chatList.addEventListener("keydown", event => {
    if (!["ArrowUp","ArrowDown"].includes(event.key)) return;
    const target = event.target.closest("button");
    const next = event.key === "ArrowUp" ? target?.previousElementSibling : target?.nextElementSibling;
    if (next) {
      event.preventDefault();
      chooseThread(next.dataset.thread);
      visitReply(next.dataset.thread);
      $('[aria-current="true"]',chatList)?.focus();
    }
  });
  findChat.addEventListener("input", () => {
    drawConversations();
    try { sessionStorage.setItem(key("find"), JSON.stringify(findChat.value)); } catch {}
  });
  const following = () => atBottom() && (!analysis() || !selected || selected === entries[0]?.id);
  for (const [key, label] of Object.entries(AGENT_NAMES)) {
    const option = new Option(label, key);
    agent.add(option);
    if (supportsOptionGraphics(agent)) setOptionGraphic(option, agentLogo(key));
  }
  const renderedLogos = new WeakMap();
  function refreshLogos() {
    if (!visible()) return;
    const windows = new Map(historyRows().map(entry => [entry.id, entry]));
    const terminal = state.scriptAppIcons?.terminal;
    function paint(slot, id) {
      const entry = windows.get(id);
      const source = entry?.iconImage || entry?.emoji || terminal || "terminal";
      if (renderedLogos.get(slot) === source) return;
      slot.innerHTML = scriptWindows.windowSymbol(entry) || applicationIcon(terminal) || icon("terminal");
      renderedLogos.set(slot, source);
    }
    paint($(".wt-logo", heading), scope);
    for (const slot of $$("[data-wt-logo]", content)) paint(slot, slot.dataset.wtLogo);
    if (viewer.open) paint($(".wt-logo", viewer), (draftImages || images)[current]?.window);
  }
  function label(control, key) {
    control.dataset.tooltip = t(key);
    control.setAttribute("aria-label", t(key));
  }
  function savedView(type) {
    try { return JSON.parse(sessionStorage.getItem(key(type))); } catch { return null; }
  }
  function remember() {
    if (!state || !visible()) return;
    const view = {scope, mode: mode.value, q: query.value, pinned, agent: agent.value, period: period.value};
    if (gallery()) view.top = list.scrollTop;
    else if (entries.length) {
      view.position = !following() ? readingPosition() : null;
      view.selected = analysis() && view.position ? selected : 0;
      view.detailTop = detail.scrollTop;
      if (analysis() && view.detailTop) view.selected = selected;
    }
    try {
      sessionStorage.setItem(key(threaded ? "thread" : page ? "page" : "view"), JSON.stringify(view));
      if (!analysis() && scope) sessionStorage.setItem(key("reading-" + scope), JSON.stringify(view));
    } catch {}
  }
  function restore(view = {}) {
    clearTimeout(debounce);
    debounce = null;
    scope = view.scope || "";
    mode.value = view.mode || "all";
    if (!mode.value) mode.value = "all";
    query.value = view.q || "";
    agent.value = analysis() && view.agent || "";
    period.value = analysis() && view.period || "0";
    selected = view.selected || 0;
    located = null;
    entries = [];
    expanded.clear();
    unread.clear();
    resume = (view.position || (view.top && gallery()) || (view.selected && view.detailTop)) ? view : null;
    if (view.position?.expanded) expanded.add(view.position.expanded);
    syncRequested = true;
    header();
    if (threaded && !scope) {
      pending?.abort();
      loading = false;
      list.replaceChildren();
      list.innerHTML = '<p class="wt-empty">' + t("wtChoose") + '</p>';
      return;
    }
    load();
  }
  function route() {
    const isPage = tab === "wtHistory";
    if (restored === state.configPath && viewTab === tab) {
      if (page) { layout(threaded); load(true); }
      return;
    }
    if (visible()) {
      if (!page && !pinned) close();
      else {
        remember();
        if (!page) savePosition();
        clearPanel();
      }
    }
    restored = state.configPath;
    viewTab = tab;
    page = isPage;
    compact = savedView("compact") === true;
    layout(page && !savedView("analysis"));
    pinned = false;
    document.body.classList.toggle("wt-page-open", page);
    panel.classList.toggle("wt-page", page);
    panel.removeAttribute("style");
    if (page) {
      $("main").append(panel);
      panel.classList.remove("hidden");
      findChat.value = savedView("find") || "";
      restore(savedView(threaded ? "thread" : "page") || {});
      if (threaded) { drawConversations(); fetchConversations(); }
    } else {
      document.body.append(panel);
      const saved = savedView("view");
      if (saved?.scope) open(saved.scope, null, saved);
    }
  }
  function populateWindows() {
    const options = [new Option(t("wtAllWindows"), "")];
    for (const item of knownWindows) {
      const name = nameOf(row(item.id)) || nameOf(item) || item.id.slice(0, 8);
      options.push(new Option(name, item.id));
    }
    if (scope && !options.some(option => option.value === scope))
      options.push(new Option(nameOf(row(scope)) || scope.slice(0, 8), scope));
    scopeSelect.replaceChildren(...options);
    scopeSelect.value = scope;
    scopeSelect.dataset.tooltip = scopeSelect.selectedOptions[0].text;
  }
  function place(x, y, w, h) {
    w = Math.min(innerWidth - 16, Math.max(w, 360));
    h = Math.min(innerHeight - 16, Math.max(h, 408));
    Object.assign(panel.style, {width: w + "px", height: h + "px",
      left: Math.max(8, Math.min(x, innerWidth - w - 8)) + "px",
      top: Math.max(8, Math.min(y, innerHeight - h - 8)) + "px"});
  }
  function savePosition() {
    if (page || !visible() || !panel.offsetWidth) return;
    const {x, y, width, height} = panel.getBoundingClientRect();
    try { localStorage.setItem(key("position"), JSON.stringify([x, y, width, height])); } catch {}
  }
  function header() {
    const current = row(scope);
    conversationHeader(current);
    const name = nameOf(current) || nameOf(entries[0]);
    const title = $("#wt-history-title");
    title.textContent = scope ? (name || t("wtHistory")) : t("wtGlobal");
    refreshLogos();
    title.dataset.tooltip = title.textContent;
    scopeSelect.setAttribute("aria-label", t("wtAllWindows"));
    agent.setAttribute("aria-label", t("wtAllAgents"));
    period.setAttribute("aria-label", t("wtPeriod"));
    list.setAttribute("aria-label", t("wtHistory"));
    detail.setAttribute("aria-label", t("wtDetail"));
    action("pin").setAttribute("aria-pressed", String(pinned));
    label(action("pin"), pinned ? "wtUnpin" : "wtPin");
    label(action("scope"), "wtOpenPage");
    label(action("close"), "close");
    query.setAttribute("aria-label", t("wtSearch"));
    mode.setAttribute("aria-label", t("wtMode"));
  }
  function open(id = "", button, saved) {
    if (id && !saved) visitReply(id);
    if (page) {
      if (id) return chooseThread(id);
      layout(false);
      scope = id;
      agent.value = query.value = "";
      period.value = "0";
      mode.value = "all";
      filter();
      query.focus({preventScroll:true});
      return;
    }
    const wasVisible = visible();
    if (wasVisible) remember();
    anchor = button || $("#all-wt-messages");
    const layer = anchor.closest("dialog") || document.body;
    if (panel.parentElement !== layer) layer.append(panel);
    if (!wasVisible) {
      let bounds;
      try { bounds = JSON.parse(localStorage.getItem(key("position"))); } catch {}
      const r = button?.closest(".script-windows-popup")?.getBoundingClientRect();
      const width = Math.min(620, innerWidth - 16), height = Math.min(690, innerHeight - 52);
      const x = r && r.right + width + 18 <= innerWidth ? r.right + 10 :
        r && r.left > width + 18 ? r.left - width - 10 : (innerWidth - width) / 2;
      place(...(Array.isArray(bounds) && bounds.length === 4 && bounds.every(Number.isFinite) ?
        bounds : [x, r?.top || (innerHeight - height) / 2, width, height]));
    }
    panel.classList.remove("hidden");
    pinned = saved?.pinned ?? pinned;
    restore(saved || savedView("reading-" + id) || {scope:id});
    if (!saved && row(id) && !row(id).closed) $("#wt-text").focus({preventScroll:true});
    else if (!saved) { query.focus({preventScroll:true}); query.select(); }
  }
  function clearPanel() {
    chat.bind("");
    requestNumber++;
    if (viewer.open) {
      deferredRefresh = false;
      viewer.close();
    }
    pending?.abort();
    thumbnails.disconnect();
    clearTimeout(debounce);
    debounce = null;
    panel.classList.add("hidden");
    list.replaceChildren();
    detail.replaceChildren();
    entries = [];
    images = [];
    expanded.clear();
    more = loading = deferredRefresh = false;
  }
  function close(restoreFocus = false) {
    if (!visible() || page) return;
    remember();
    savePosition();
    clearPanel();
    try { sessionStorage.removeItem(key("view")); } catch {}
    if (restoreFocus && anchor?.isConnected) anchor.focus({preventScroll: true});
  }
  function sync() {
    if (!state?.windowMessages) return;
    const windows = historyRows();
    const changed = windows.filter(r => analysis() || r.id === scope).map(r =>
      [r.id, r.messageCount || 0, r.historyVersion || 0, r.closed, r.alias].join("/")).join("|");
    if (visible()) {
      if (threaded) {
        drawConversations();
        const signature = windows.map(r => [r.id,r.messageCount,r.historyVersion,r.replyAt].join("/")).join("|");
        if (signature !== conversationStamp) { conversationStamp = signature; fetchConversations(); }
      }
      header();
      acknowledge();
      if (stamp !== changed && !debounce) {
        if (viewer.open || loading) deferredRefresh = true;
        else load(true);
      }
    }
    stamp = changed;
  }

  const thumbnails = new IntersectionObserver(changes => {
    for (const item of changes) {
      if (!item.isIntersecting) continue;
      thumbnails.unobserve(item.target);
      const img = item.target;
      imageData(+img.dataset.thumb, "thumbnail", pending.signal).then(data => img.src = data)
        .catch(() => img.alt = t("wtMissing"));
    }
  }, {root: content, rootMargin: "180px"});
  async function imageData(id, operation, signal) {
    const image = draftImages?.find(item => item.id === id);
    const blob = image ? await call("draft-image", {window:image.window,path:image.path,action:operation},signal,true) :
      await call(operation, {id:Math.abs(id), reply:id < 0}, signal, true);
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result);
      reader.onerror = reject;
      reader.readAsDataURL(blob);
    });
  }
  function control(op, graphic, description, extra = "") {
    return '<button type="button" class="icon-button" data-msg="' + op + '" aria-label="' +
      escapeHtml(t(description)) + '"' + tooltipAttributes(t(description)) + extra + '>' + icon(graphic) + '</button>';
  }
  function tile(image) {
    const name = image.path.split(/[\\/]/).pop();
    return '<div class="wt-tile" data-image-id="' + image.id + '"><button type="button" data-msg="preview"' +
      tooltipAttributes(image.path) + '><img data-thumb="' + image.id + '" alt="' + escapeHtml(name) + '"></button>' +
      control("folder", "folder", "wtReveal") + (mode.value === "images" ?
        logoSlot(image.window) + control("locate", "chat", "wtLocate") : "") + '</div>';
  }
  // Render only inert Markdown. Never load a URL or interpret an agent's raw HTML.
  function inline(text) {
    return escapeHtml(text).replace(/(\x60[^\x60\n]+\x60)|\*\*([^*\n]+)\*\*|~~([^~\n]+)~~/g,
      (_, code, bold, strike) => code ? "<code>" + code.slice(1,-1) + "</code>" :
        bold ? "<strong>" + bold + "</strong>" : "<s>" + strike + "</s>");
  }
  function markdown(text) {
    const lines = text.replaceAll("\r", "").split("\n");
    const html = [];
    const cells = line => line.trim().replace(/^\||\|$/g, "").split("|").map(x => x.trim());
    const tr = (line, tag) => "<tr>" + cells(line).map(c => "<" + tag + ">" + inline(c) + "</" + tag + ">").join("") + "</tr>";
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];
      if (!line.trim()) continue;
      const fence = line.match(/^\s*(\x60{3,}|~{3,})(.*)$/);
      if (fence) {
        const block = [];
        while (++i < lines.length && !lines[i].trimStart().startsWith(fence[1])) block.push(lines[i]);
        html.push('<div class="wt-code"><div>' + escapeHtml(fence[2].trim()) + control("code","copy","wtCopyCode") +
          '</div><pre><code>' + escapeHtml(block.join("\n")) + '</code></pre></div>');
      } else if (line.includes("|") && lines[i+1]?.includes("|") &&
                 cells(lines[i+1]).every(cell => /^:?-{2,}:?$/.test(cell))) {
        html.push('<div class="wt-table"><table><thead>' + tr(line, "th") + "</thead><tbody>");
        i++;
        while (lines[i+1]?.includes("|")) html.push(tr(lines[++i], "td"));
        html.push("</tbody></table></div>");
      } else if (/^#{1,6}\s/.test(line)) html.push("<h4>" + inline(line.replace(/^#+\s+/, "")) + "</h4>");
      else if (/^>\s?/.test(line)) html.push("<blockquote>" + inline(line.replace(/^>\s?/, "")) + "</blockquote>");
      else if (/^\s*[-*+]\s+/.test(line)) html.push('<div class="wt-bullet">' + inline(line.replace(/^\s*[-*+]\s+/, "")) + "</div>");
      else html.push("<p>" + inline(line) + "</p>");
    }
    return html.join("");
  }
  function response(item, count) {
    const reply = item.reply;
    const owner = row(item.window);
    const body = reply.body;
    const name = AGENT_NAMES[reply.agent] || reply.agent;
    const time = new Date(reply.created).toLocaleTimeString(language === "zh" ? "zh-CN" : "en-GB", {hour12:false});
    return '<section class="wt-reply" data-message-id="' + item.id + '"><div class="wt-message-meta">' +
      agentLogo(reply.agent) + '<b>' + escapeHtml(name) + '</b>' +
      (count > 1 ? '<span class="wt-shared">' + t("wtShared", {count}) + '</span>' : "") +
      '<time>' + escapeHtml(time) + '</time><div class="wt-message-actions">' +
      control("copy", "copy", "wtCopyReply") + (owner && !owner.closed && (!owner.runtime || state.taskProtection) ? control("quote", "quote", "wtQuoteReply") : "") +
      control("forward", "forward", "wtForwardReply") + '</div></div>' +
      '<div class="wt-markdown">' + markdown(body) + '</div>' +
      (reply.images.length ? '<div class="wt-pictures">' + reply.images.map(tile).join("") + '</div>' : "") + '</section>';
  }
  function message(item) {
    const owner = row(item.window);
    const when = new Date(item.created).toLocaleString(language === "zh" ? "zh-CN" : "en-GB", {
      year:"numeric", month:"2-digit", day:"2-digit", hour:"2-digit", minute:"2-digit", second:"2-digit", hour12:false,
    });
    const body = item.images.reduce((value, image) => value.replaceAll('"' + image.path + '"', "")
      .replaceAll("'" + image.path + "'", "").replaceAll(image.path, ""), item.body).trim();
    const status = item.reply || item.matchState === "waiting" ? "received" : item.status;
    return '<article data-message-id="' + item.id + '"><div class="wt-message-meta">' + logoSlot(item.window) +
      '<time' + tooltipAttributes(when) + '>' + escapeHtml(analysis() || compact ? when : when.slice(-8)) +
      '</time><span class="wt-' + item.status + '">' + t("wtStatus." + status) +
      '</span><div class="wt-message-actions">' +
      control("favorite", "star", item.favorite ? "wtUnstar" : "wtStar", ' aria-pressed="' + !!item.favorite + '"') +
      control("copy", "copy", "wtCopy") +
      (owner && !owner.closed && (!owner.runtime || state.taskProtection) ? control("quote", "quote", "wtQuote") : "") +
      control("forward", "forward", "wtForward") + control("delete", "trash", "wtDelete") +
      '</div></div>' + (body ? '<div class="wt-body" dir="auto">' + escapeHtml(body) + '</div>' : "") +
      (item.images.length ? '<div class="wt-pictures">' + item.images.map(tile).join("") + '</div>' : "") + '</article>';
  }
  function grouped() {
    const groups = new Map();
    for (const item of entries) {
      const key = item.reply?.turn || item.id;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(item);
    }
    return Array.from(groups.values());
  }

  function matchHint(item) {
    if (!state.windowReplies || item.status === "failed" || item.reply) return "";
    return t("wtMatch." + (item.matchState || "unlinked"));
  }

  function fullTurn(group) {
    const item = group[0], hint = matchHint(item);
    const answer = item.reply ? response(item, group.length) :
      (hint ? '<small class="wt-unlinked">' + escapeHtml(hint) + '</small>' : "");
    return '<div class="wt-turn">' + group.slice().reverse().map(message).join("") + answer + '</div>';
  }

  // Work on plain text only. A match in a long reply should be visible before opening it.
  function hit(text) {
    const lower = text.normalize("NFKC").toLowerCase();
    let result;
    for (const pattern of searchTerms) {
      const found = pattern.exec(lower);
      if (found && (!result || found.index < result.index)) result = {index:found.index, length:found[0].length};
    }
    return result;
  }
  function patterns() {
    return query.value.normalize("NFKC").toLowerCase().split(/\s+/).filter(Boolean).map(term => {
      const compact = term.replace(/[\s._/\\·-]/g, "");
      if (/^[\p{L}\p{N}]+$/u.test(compact)) return new RegExp([...compact].join("[\\s._/\\\\·-]*"), "u");
      return new RegExp(term.replace(/[.*+?^$(){}|[\]\\]/g, "\\$&"));
    });
  }
  function highlight(container) {
    if (!searchTerms.length) return;
    for (const body of $$(".wt-markdown, .wt-body", container)) {
      const nodes = document.createTreeWalker(body, NodeFilter.SHOW_TEXT);
      const hits = [];
      while (nodes.nextNode()) {
        const node = nodes.currentNode, match = hit(node.data);
        if (match) hits.push({node,...match});
      }
      for (const {node,index,length} of hits) {
        const mark = document.createElement("mark");
        mark.textContent = node.data.slice(index,index+length);
        node.replaceWith(node.data.slice(0,index),mark,node.data.slice(index+length));
      }
    }
    const mark = $("mark", container);
    if (mark && mark.getBoundingClientRect().bottom > (analysis() ? detail : list).getBoundingClientRect().bottom)
      mark.scrollIntoView({block:"center"});
  }
  function excerpt(body, pictures) {
    const text = body.replace(/\s+/g, " ").trim() || pictures.map(image => image.path).join(" ");
    const match = searchTerms.length && hit(text);
    const from = match ? Math.max(0, match.index - 10) : 0;
    const end = from + 200;
    const parts = match ? escapeHtml(text.slice(from, match.index)) + "<mark>" +
      escapeHtml(text.slice(match.index, match.index + match.length)) + "</mark>" +
      escapeHtml(text.slice(match.index + match.length, end)) : escapeHtml(text.slice(0, end));
    return (from ? "…" : "") + parts + (end < text.length ? "…" : "");
  }
  function shortTime(value) {
    const date = new Date(value);
    const pad = n => String(n).padStart(2, "0");
    return pad(date.getMonth()+1) + "-" + pad(date.getDate()) + " " + pad(date.getHours()) + ":" + pad(date.getMinutes());
  }
  function decorate(item, reply) {
    const data = reply ? item.reply : item;
    const count = data.images.length;
    return (!reply && item.favorite ? '<span class="wt-star">★</span>' : "") +
      (count ? '<span class="wt-image-count">' + icon("image") + count + '</span>' : "");
  }
  function nameLine(item) {
    const live = row(item.window);
    const name = nameOf(live) || nameOf(item) || item.window.slice(0, 8);
    return logoSlot(item.window) + '<strong' + tooltipAttributes(name) + '>' + escapeHtml(name) + '</strong>' +
      '<time>' + shortTime(item.created) + '</time>';
  }
  function summaryRow(group) {
    const item = group[0], reply = item.reply;
    const prompts = group.slice().reverse().map(m => '<span class="wt-preview-line"><b>' + t("wtMe") +
      '</b><span>' + excerpt(m.body, m.images) + '</span>' + decorate(m, false) + '</span>').join("");
    const hint = item.status === "failed" ? t("wtStatus.failed") : matchHint(item);
    const answer = reply ? '<span class="wt-preview-line is-reply">' + agentLogo(reply.agent) + '<span>' +
      excerpt(reply.body, reply.images) + '</span>' + decorate(item, true) + '</span>' :
      '<span class="wt-summary-hint wt-' + item.status + '">' + escapeHtml(hint) + '</span>';
    return '<button type="button" class="wt-summary" data-msg="select" data-message-id="' + item.id +
      '"><span class="wt-summary-name">' + nameLine(item) + '</span>' + prompts + answer + '</button>';
  }
  function compactRow(item, reply, count) {
    const data = reply ? item.reply : item;
    const key = reply ? data.turn : item.id, full = expanded.has(key);
    const name = reply ? AGENT_NAMES[data.agent] : t("wtMe");
    const hint = !reply && (item.status !== "sent" ? t("wtStatus." + item.status) : matchHint(item));
    const badge = hint ? '<span class="wt-flag wt-' + item.status + '"' + tooltipAttributes(hint) + '>' +
      icon(item.status === "sent" ? "clock" : "alert") + '</span>' : "";
    if (!compact) {
      const rich = reply ? response(item, count) : message(item);
      const fold = !searchTerms.length && (data.body.length > 300 || data.body.split("\n").length > 8);
      return '<div class="wt-entry' + (reply ? ' is-reply' : '') + (fold && !full ? ' wt-clamped' : '') +
        '" data-message-id="' + item.id + '">' + rich +
        (fold ? '<button type="button" class="wt-more text-button" data-msg="expand" aria-expanded="' + full +
          '">' + t(full ? "wtLess" : "wtMore") + '</button>' : "") +
        (!reply && hint && item.status === "sent" ? '<small class="wt-unlinked">' + escapeHtml(hint) + '</small>' : "") +
        '</div>';
    }
    const preview = full ? escapeHtml(name) : excerpt(data.body, data.images);
    return '<div class="wt-entry' + (reply ? ' is-reply' : '') + '" data-message-id="' + item.id +
      '"><button type="button" class="wt-line" data-msg="expand" aria-expanded="' + full + '">' +
      (reply ? agentLogo(data.agent) : '<b>' + t("wtMe") + '</b>') +
      '<span class="wt-excerpt">' + preview + '</span>' + badge + decorate(item, reply) +
      '<time>' + shortTime(data.created) + '</time>' + icon("right") + '</button>' +
      (full ? (reply ? response(item,count) : message(item) + (hint ? '<small class="wt-unlinked">' +
        escapeHtml(hint) + '</small>' : "")) : "") + '</div>';
  }
  function compactTurn(group) {
    const item = group[0];
    let day = dayOf(group.at(-1).created);
    function line(message, reply) {
      const next = dayOf((reply ? message.reply : message).created);
      const divider = day !== next ? dayDivider(next) : "";
      day = next;
      return divider + compactRow(message, reply, group.length);
    }
    return '<div class="wt-turn">' + group.slice().reverse().map(m => line(m, false)).join("") +
      (item.reply ? line(item, true) : "") + '</div>';
  }
  function observe(container) {
    $$("img[data-thumb]:not([src])", container).forEach(img => thumbnails.observe(img));
  }
  function select(id, keep = false) {
    const group = grouped().find(items => items.some(item => item.id === id));
    if (!group) { detail.replaceChildren(); selected = 0; return; }
    const item = group[0];
    const top = keep && selected === item.id ? detail.scrollTop : 0;
    selected = item.id;
    const active = $(".wt-summary[aria-current]", list);
    active?.removeAttribute("aria-current");
    $('.wt-summary[data-message-id="' + selected + '"]', list)?.setAttribute("aria-current","true");
    const name = nameOf(row(item.window)) || nameOf(item) || item.window.slice(0, 8);
    detail.innerHTML = '<div class="wt-detail-head">' + logoSlot(item.window) +
      '<strong' + tooltipAttributes(name) + '>' + escapeHtml(name) + '</strong>' +
      (row(item.window)?.closed ? '<span>' + t("wtClosed") + '</span>' : "") +
      '<button type="button" class="secondary" data-open-thread="' + item.window + '">' + t("wtOpenChat") + '</button></div>' + fullTurn(group);
    observe(detail);
    refreshLogos();
    detail.scrollTop = top;
    highlight(detail);
    if (keep && top) detail.scrollTop = top;
    if (!loading) {
      updateJump();
      remember();
    }
  }
  function dayOf(value) {
    const date = new Date(value);
    date.setHours(0,0,0,0);
    return date.getTime();
  }
  function dayDivider(day) {
    const now = new Date(), date = new Date(day);
    let label;
    if (day === dayOf(now)) label = t("wtToday");
    else if (day === dayOf(now.setDate(now.getDate()-1))) label = t("wtYesterday");
    else label = date.toLocaleDateString(language === "zh" ? "zh-CN" : "en-GB", {
      month:"short", day:"numeric", year:date.getFullYear() !== new Date().getFullYear() ? "numeric" : undefined,
    });
    return '<div class="wt-day" data-day="' + day + '">' + escapeHtml(label) + '</div>';
  }

  // The API cursor runs newest first. Keep that order for fetching, with oldest first in the DOM.
  function renderTurns(groups, older) {
    const existing = new Map();
    if (older) {
      for (const node of $$(":scope > [data-turn-id]", list)) existing.set(+node.dataset.turnId,node);
    }
    for (const group of groups) {
      const id = group[0].id;
      let node = existing.get(id);
      if (!node || Number(node.dataset.size) !== group.length) {
        const html = analysis() ? summaryRow(group) : compactTurn(group);
        if (node) {
          node.insertAdjacentHTML("beforebegin", html);
          const old = node;
          node = old.previousElementSibling;
          old.remove();
        } else {
          list.insertAdjacentHTML("afterbegin", html);
          node = list.firstElementChild;
        }
        node.dataset.turnId = id;
        node.dataset.size = group.length;
      }
    }
    // A batch can extend an existing day, or even the first shared reply.
    const nodes = $$(":scope > [data-turn-id]", list);
    let day;
    for (let i = 0; i < nodes.length; i++) {
      const group = groups[groups.length - i - 1], node = nodes[i];
      const start = dayOf((analysis() ? group[0] : group.at(-1)).created);
      const divider = node.previousElementSibling;
      if (divider?.classList.contains("wt-day")) {
        if (start === day) divider.remove();
        else if (+divider.dataset.day !== start) divider.outerHTML = dayDivider(start);
      } else if (start !== day) node.insertAdjacentHTML("beforebegin", dayDivider(start));
      day = dayOf(!analysis() && group[0].reply ? group[0].reply.created : group[0].created);
    }
  }
  function measureLongMessages() {
    const rows = $$(".wt-clamped", list);
    const fits = rows.filter(entry => {
      const body = $(".wt-body, .wt-markdown", entry);
      return !body || body.scrollHeight <= body.clientHeight + 1;
    });
    for (const entry of fits) {
      entry.classList.remove("wt-clamped");
      $(".wt-more", entry)?.remove();
    }
  }
  function draw(older = false) {
    const empty = !entries.length;
    list.classList.toggle("wt-gallery", gallery());
    content.classList.toggle("wt-no-detail", empty || gallery());
    if (!older || empty) {
      thumbnails.disconnect();
      list.replaceChildren();
      detail.replaceChildren();
    }
    if (empty) {
      selected = 0;
      list.innerHTML = '<p class="wt-empty">' +
        escapeHtml(t(query.value || scope && analysis() || agent.value || +period.value || mode.value !== "all" ?
          "wtNoMatches" : "wtEmpty")) + '</p>';
    } else if (gallery()) {
      list.insertAdjacentHTML("beforeend", images.slice(list.childElementCount).map(tile).join(""));
    } else {
      const groups = grouped();
      renderTurns(groups, older);
      if (analysis()) {
        const group = groups.find(g => g.some(m => m.id === selected)) || groups[0];
        if (!older || !$(".wt-summary[aria-current]",list)) select(group[0].id, true);
      } else if (searchTerms.length && !older && (!compact || expanded.size)) highlight(list);
    }
    measureLongMessages();
    observe(list);
    header();
    action("back").classList.toggle("hidden", !located);
  }
  function since() {
    if (!+period.value) return 0;
    const date = new Date();
    date.setHours(0,0,0,0);
    date.setDate(date.getDate() + 1 - Number(period.value));
    return date.getTime();
  }
  // Measure the first visible message, including how far it extends above the viewport.
  // Retaining its ID handles variable heights, day labels and newly linked replies.
  function readingPosition() {
    const rows = $$(analysis() ? ".wt-summary" : ".wt-entry", list);
    const top = list.getBoundingClientRect().top;
    let lo = 0, hi = rows.length;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (rows[mid].getBoundingClientRect().bottom <= top) lo = mid + 1;
      else hi = mid;
    }
    const row = rows[lo];
    if (!row) return null;
    const id = Number(row.dataset.messageId), reply = row.classList.contains("is-reply");
    const key = reply ? entries.find(m => m.id === id)?.reply?.turn : id;
    return {id, created:entries.find(m => m.id === id)?.created, reply, offset:row.getBoundingClientRect().top - top,
      expanded:expanded.has(key) ? key : undefined, fromBottom:list.scrollHeight-list.scrollTop};
  }
  function restorePosition(position) {
    const selector = analysis() ? ".wt-summary" : position.reply ? ".wt-entry.is-reply" : ".wt-entry:not(.is-reply)";
    const target = $(selector + '[data-message-id="' + Number(position.id) + '"]',list);
    if (target) list.scrollTop += target.getBoundingClientRect().top - list.getBoundingClientRect().top - position.offset;
    else list.scrollTop = list.scrollHeight - position.fromBottom;
  }
  function countNew(previous, batch) {
    const seen = new Set(previous.filter(m => m.reply).map(m => m.reply.turn));
    for (const item of batch) {
      if (chronological(item,previous[0]) > 0) unread.add(item.id);
      if (item.reply && !seen.has(item.reply.turn) && chronological(item,previous.at(-1)) >= 0)
        unread.add(item.reply.turn);
    }
  }
  function updateJump() {
    acknowledge();
    const jump = action("latest");
    if (following()) unread.clear();
    const show = !gallery() && entries.length && (!following() || located);
    jump.classList.toggle("hidden", !show);
    action("top").classList.toggle("hidden", !gallery() || list.scrollTop < list.clientHeight);
    if (!show) return;
    const label = unread.size ? t(unread.size === 1 ? "wtNewOne" : "wtNew", {count:unread.size}) : t("wtLatest");
    if (jump.textContent !== label) {
      jump.innerHTML = icon("down") + "<span>" + escapeHtml(label) + "</span>";
      jump.classList.toggle("has-new", unread.size > 0);
    }
  }
  function jumpLatest() {
    if (located) { filter(); return; }
    if (analysis() && entries.length && selected !== entries[0].id) select(entries[0].id);
    list.scrollTop = list.scrollHeight;
    updateJump();
    remember();
  }
  function trackScroll() {
    if (!visible() || !list.clientHeight || loading || debounce) return;
    updateJump();
    const nearEdge = gallery() ? list.scrollHeight - list.scrollTop - list.clientHeight < 220 :
      list.scrollTop < 140 && (!atBottom() || list.scrollHeight <= list.clientHeight);
    if (more && nearEdge) load(true, true);
  }
  list.addEventListener("scroll", trackScroll, {passive:true});
  new ResizeObserver(() => {
    // A narrower popup or a taller draft reflows the chat. Keep following only
    // when the reader was already at the latest message before the resize.
    if (visible() && !loading && !gallery() && !analysis() && !located &&
        action("latest").classList.contains("hidden")) list.scrollTop = list.scrollHeight;
    trackScroll();
  }).observe(list);
  window.addEventListener("pagehide", remember);

  async function load(keepScroll = false, older = false) {
    if (!visible() || threaded && !scope) return;
    if (older && (loading || !more)) return;
    if (!older) pending?.abort();
    const loadRequest = older ? pending : (pending = new AbortController());
    const before = older ? entries.at(-1).id : located || 0;
    const previous = keepScroll && !older ? entries : [];
    if (!older) searchTerms = patterns();
    loading = true;
    note.textContent = t("loading");
    if (!keepScroll) {
      entries = [];
      more = false;
      list.replaceChildren();
      detail.replaceChildren();
      counts.replaceChildren();
      action("latest").classList.add("hidden");
    }
    try {
      const criteria = {window:scope, query:query.value.trim(), mode:mode.value, agent:agent.value, since:since()};
      const result = await call("search", {...criteria, before, inclusive:!!located && !older, summary:analysis() && !older, sync:syncRequested}, loadRequest.signal);
      if (loadRequest !== pending || loadRequest.signal.aborted) return;
      syncRequested = false;
      // Catch up across a burst, or fetch just enough for a saved reading position.
      const target = previous[0] || resume?.position;
      const needsEarlier = last => target?.created ? chronological(last,target) > 0 :
        last?.id > (target?.id || resume?.selected || Infinity);
      while (!older && !gallery() && result.more && needsEarlier(result.items.at(-1))) {
        const batch = await call("search", {...criteria, before:result.items.at(-1).id}, loadRequest.signal);
        if (loadRequest !== pending || loadRequest.signal.aborted) return;
        result.items.push(...batch.items);
        result.more = batch.more;
      }
      // The reader may have moved while the request was in flight.
      const top = list.scrollTop, detailTop = detail.scrollTop, lastSelected = selected;
      const follow = !older && following();
      const position = !gallery() && keepScroll && !follow ? readingPosition() : null;
      if (result.counts) {
        knownWindows = result.windows;
        populateWindows();
        counts.innerHTML = ["messages","replies","windows"].map(key =>
          '<span><b>' + result.counts[key] + '</b> ' + t("wtTotal." + key) + '</span>').join("");
      }
      for (const item of result.items) {
        if (item.reply) {
          // Submitted images and reply images have separate numeric IDs.
          item.reply.images = item.reply.images.map(image => ({...image, id:-image.id}));
        }
      }
      if (previous.length && !gallery()) {
        if (follow && !resume) selected = 0;
        else if (!resume) countNew(previous, result.items);
      }
      const last = result.items.at(-1);
      const retained = result.more && last && previous.length && chronological(last,previous[0]) <= 0 ?
        previous.filter(item => chronological(item,last) < 0) : [];
      if (older) entries.push(...result.items);
      else entries = result.items.concat(retained);
      if (!retained.length) more = result.more;
      const seen = new Set();
      images = [];
      for (const item of entries) {
        for (const image of [...item.images, ...(item.reply?.images || [])]) {
          if (!seen.has(image.id)) images.push({...image, message:item.id, window:item.window});
          seen.add(image.id);
        }
      }
      draw(older);
      if (gallery()) {
        if (resume && more && resume.top > list.scrollHeight - list.clientHeight) {
          loading = false;
          return load(true,true);
        }
        list.scrollTop = resume?.top ?? (keepScroll ? top : 0);
      } else {
        if (resume?.position || position) restorePosition(resume?.position || position);
        else list.scrollTop = list.scrollHeight;
        if (analysis() && selected === lastSelected && (resume?.detailTop || detailTop))
          detail.scrollTop = resume?.detailTop || detailTop;
        if (located && !older) {
          const target = $('[data-message-id="' + located + '"]', list);
          target?.classList.add("wt-located");
          target?.scrollIntoView({block:"nearest"});
        }
      }
      resume = null;
      note.textContent = t("wtLocal");
      loading = false;
      updateJump();
      requestAnimationFrame(trackScroll);
    } catch (error) {
      if (loadRequest.signal.aborted || loadRequest !== pending) return;
      loading = false;
      note.textContent = errorText(error);
    }
    if (deferredRefresh && !viewer.open) {
      deferredRefresh = false;
      load(true);
    }
  }
  function filter() {
    clearTimeout(debounce);
    debounce = null;
    located = resume = null;
    selected = 0;
    expanded.clear();
    unread.clear();
    entries = [];
    list.scrollTop = detail.scrollTop = 0;
    remember();
    load();
  }
  query.addEventListener("input", () => {
    clearTimeout(debounce);
    debounce = setTimeout(filter, 165);
  });
  query.addEventListener("keydown", event => { if (event.key === "Enter" && !event.isComposing) filter(); });
  for (const field of [mode,agent,period,scopeSelect]) field.addEventListener("change", () => {
    if (field === scopeSelect) scope = field.value;
    filter();
  });
  panel.addEventListener("click", event => {
    switch (event.target.closest("[data-history]")?.dataset.history) {
      case "analysis":
        if (!threaded) break;
        remember();
        layout(false);
        restore(savedView("page") || {});
        break;
      case "threads":
        if (threaded) break;
        remember();
        layout(true);
        restore(savedView("thread") || {});
        drawConversations();
        fetchConversations();
        break;
      case "density": {
        const position = following() ? null : readingPosition();
        compact = !compact;
        try { sessionStorage.setItem(key("compact"), JSON.stringify(compact)); } catch {}
        layout(threaded);
        expanded.clear();
        draw();
        if (position) restorePosition(position);
        else list.scrollTop = list.scrollHeight;
        updateJump();
        break;
      }
      case "scope":
        remember();
        try {
          sessionStorage.setItem(key("analysis"), "false");
          sessionStorage.setItem(key("thread"), JSON.stringify(savedView("reading-"+scope) || {scope}));
        } catch {}
        $("#all-wt-messages").click();
        break;
      case "pin": pinned = !pinned; header(); remember(); break;
      case "close": close(true); break;
      case "top": list.scrollTop = 0; break;
      case "latest": jumpLatest(); visitReply(scope); break;
      case "back": mode.value = "images"; filter(); resume = {top:galleryTop}; break;
      case "reset":
        scope = agent.value = query.value = "";
        period.value = "0";
        mode.value = "all";
        filter();
        query.focus();
        break;
    }
  });
  list.addEventListener("keydown", event => {
    const item = event.target.closest(".wt-summary");
    if (!item || !["ArrowUp","ArrowDown"].includes(event.key)) return;
    const neighbor = event.key === "ArrowUp" ? "previousElementSibling" : "nextElementSibling";
    let next = item[neighbor];
    if (next?.classList.contains("wt-day")) next = next[neighbor];
    if (next) {
      event.preventDefault();
      next.focus({preventScroll:true});
      next.scrollIntoView({block:"nearest"});
      select(Number(next.dataset.messageId));
    }
  });
  function destPicker(item, button) {
    $(".wt-targets", content)?.remove();
    const targets = historyRows().filter(target => !target.closed && target.id !== item.window && (!target.runtime || state.taskProtection));
    if (!targets.length) { note.textContent = t("wtNoTargets"); return; }
    const container = document.createElement("div");
    container.className = "wt-targets";
    container.innerHTML = '<strong>' + escapeHtml(t("wtPick")) + '</strong>' + control("cancel", "close", "cancel") +
      targets.map(target => '<button type="button" class="wt-target" data-msg="target" data-target="' +
        escapeHtml(target.id) + '">' + logoSlot(target.id) + '<span>' +
        escapeHtml([nameOf(target), target.agentCwd || target.cwd || target.agent].filter(Boolean).join(" · ")) +
        '</span></button>').join("");
    button.closest(".wt-reply,article").append(container);
    refreshLogos();
    $(".wt-target", container).focus();
  }
  content.addEventListener("click", async event => {
    const openId = event.target.closest("[data-open-thread]")?.dataset.openThread;
    if (openId) { chooseThread(openId,true); visitReply(openId); fetchConversations(); return; }
    const button = event.target.closest("[data-msg]");
    if (!button) return;
    const op = button.dataset.msg;
    const image = images.find(i => i.id === Number(button.closest("[data-image-id]")?.dataset.imageId));
    const item = entries.find(m => m.id === (image?.message || Number(button.closest("[data-message-id]")?.dataset.messageId)));
    if (!item) return;
    const id = item.id;
    const reply = !!button.closest(".wt-reply");
    try {
      if (op === "select") return select(id);
      if (op === "expand") {
        const container = button.closest(".wt-entry");
        const replyLine = container.classList.contains("is-reply");
        const key = replyLine ? item.reply.turn : id;
        if (expanded.has(key)) expanded.delete(key);
        else expanded.add(key);
        const parent = container.parentElement;
        const count = $$(".wt-entry:not(.is-reply)", parent).length;
        const index = Array.from(parent.children).indexOf(container);
        container.outerHTML = compactRow(item, replyLine, count);
        const next = parent.children[index];
        observe(next);
        refreshLogos();
        $(".wt-line,.wt-more", next).focus({preventScroll:true});
        const bounds = next.getBoundingClientRect(), viewport = list.getBoundingClientRect();
        if (bounds.top < viewport.top || bounds.bottom > viewport.bottom)
          next.scrollIntoView({block:bounds.height >= viewport.height ? "start" : "nearest"});
        if (expanded.has(key)) highlight(next);
        return;
      }
      if (op === "code") {
        await navigator.clipboard.writeText($("pre", button.closest(".wt-code")).textContent);
        note.textContent = t("wtCopied");
      }
      if (op === "preview") return showImage(images.indexOf(image));
      if (op === "folder") await call("reveal", {id: Math.abs(image.id), reply:image.id < 0});
      if (op === "locate") {
        galleryTop = list.scrollTop;
        mode.value = "all";
        resume = null;
        located = selected = id;
        expanded.add(id);
        if (item.reply) expanded.add(item.reply.turn);
        await load();
      }
      if (op === "favorite") {
        await call("favorite", {id, value: !item.favorite});
        if (mode.value === "favorites") {
          entries = entries.filter(entry => entry.id !== id);
          return load(true);
        }
        item.favorite = !item.favorite;
        button.setAttribute("aria-pressed", String(item.favorite));
        label(button, item.favorite ? "wtUnstar" : "wtStar");
        const holder = analysis() ? $(".wt-summary[aria-current]", list) :
          button.closest(".wt-entry");
        if (analysis() && holder) {
          const group = grouped().find(items => items.some(m => m.id === id));
          if (group) {
            const template = document.createElement("template");
            template.innerHTML = summaryRow(group);
            holder.replaceChildren(...template.content.firstElementChild.childNodes);
            refreshLogos();
          }
        } else if (holder && compact) {
          const line = $(".wt-line", holder);
          $(".wt-star", line)?.remove();
          if (item.favorite) $("time", line).insertAdjacentHTML("beforebegin", '<span class="wt-star">★</span>');
        }
      }
      if (op === "copy") {
        await navigator.clipboard.writeText(reply ? item.reply.body : item.body);
        note.textContent = t("wtCopied");
      }
      if (op === "delete") {
        openAction(t("wtDelete"), t("wtConfirm", {name:nameOf(item)}) + "\n\n" + item.body.slice(0, 180),
          async () => {
            await call("delete", {id, confirmed:true});
            entries = entries.filter(entry => entry.id !== id);
            if (located === id) { located = null; mode.value = "images"; remember(); }
            await load(true);
          }, true, "wtDelete");
      }
      if (op === "forward") destPicker(item, button);
      if (op === "cancel") button.closest(".wt-targets").remove();
      if (op === "quote" || op === "target") {
        const target = row(button.dataset.target || item.window);
        if (!target || target.closed || (target.runtime && !state.taskProtection)) { note.textContent = t("error.agent_window_closed"); return; }
        button.disabled = true;
        const origin = scope;
        try {
          const result = await call("quote", {id,reply});
          if (!visible() || scope !== origin || !button.isConnected) return;
          $(".wt-targets", content)?.remove();
          if (analysis() || target.id !== scope) {
            chooseThread(target.id, true);
            if (threaded) fetchConversations();
          }
          await chat.append(target.id, result.text);
        } finally { button.disabled = false; }
      }
    } catch (error) { note.textContent = errorText(error); }
  });

  function transform() {
    photo.style.transform = "translate(" + dx + "px," + dy + "px) scale(" + scale + ")";
    view("fit").textContent = Math.round(scale * 100) + "%";
  }
  function zoom(factor) {
    scale = Math.min(10, Math.max(.2, scale * factor));
    transform();
  }
  async function showImage(index) {
    const album = draftImages || images;
    if (!album.length) return;
    current = (index + album.length) % album.length;
    const image = album[current], status = $("#wt-viewer-note");
    const title = $("#wt-viewer-name");
    title.textContent = image.path.split(/[\\/]/).pop();
    title.dataset.tooltip = image.path;
    $("#wt-image-index").textContent = (current + 1) + " / " + album.length;
    for (const button of $$("[data-view]", viewer)) label(button, "wtView." + button.dataset.view);
    view("next").disabled = view("previous").disabled = album.length < 2;
    view("copy").disabled = true;
    view("folder").disabled = false;
    if (!viewer.open) viewer.showModal();
    refreshLogos();
    loadingPhoto?.abort();
    const controller = loadingPhoto = new AbortController();
    status.textContent = t("loading");
    scale = 1;
    dx = dy = 0;
    transform();
    photo.removeAttribute("src");
    const preview = $('[data-thumb="' + image.id + '"]', content);
    if (preview?.src) photo.src = preview.src;
    try {
      const data = await imageData(image.id, "original", controller.signal);
      if (controller.signal.aborted) return;
      photo.src = data;
      await photo.decode();
      if (!controller.signal.aborted) status.textContent = image.path;
    } catch {
      if (controller.signal.aborted) return;
      view("folder").disabled = true;
      status.textContent = t("wtMissing");
      if (!preview?.src) {
        try {
          const data = await imageData(image.id, "thumbnail", controller.signal);
          if (!controller.signal.aborted) photo.src = data;
        } catch { return; }
      }
    }
    if (!controller.signal.aborted) view("copy").disabled = false;
  }
  viewer.addEventListener("click", async event => {
    const op = event.target.closest("[data-view]")?.dataset.view;
    const status = $("#wt-viewer-note");
    try {
      if (op === "previous") return showImage(current - 1);
      if (op === "next") return showImage(current + 1);
      if (op === "out" || op === "in") zoom(op === "in" ? 1.25 : .8);
      if (op === "fit") { scale = 1; dx = dy = 0; transform(); }
      if (op === "folder") {
        const image = (draftImages || images)[current];
        if (image.draft) await call("draft-image", {window:image.window,path:image.path,action:"reveal"});
        else await call("reveal", {id:Math.abs(image.id),reply:image.id < 0});
      }
      if (op === "copy") {
        const canvas = document.createElement("canvas");
        canvas.width = photo.naturalWidth;
        canvas.height = photo.naturalHeight;
        canvas.getContext("2d").drawImage(photo, 0, 0);
        const data = await new Promise(resolve => canvas.toBlob(resolve, "image/png"));
        await navigator.clipboard.write([new ClipboardItem({"image/png": data})]);
        status.textContent = t("wtCopied");
      }
      if (op === "close" || event.target === viewer) viewer.close();
    } catch (error) { status.textContent = error.code ? errorText(error) : t("wtCopyError"); }
  });
  viewer.addEventListener("close", () => {
    draftImages = null;
    loadingPhoto?.abort();
    photo.removeAttribute("src");
    if (deferredRefresh) { deferredRefresh = false; load(true); }
  });
  viewer.addEventListener("keydown", event => {
    if (event.key === "ArrowLeft") showImage(current - 1);
    if (event.key === "ArrowRight") showImage(current + 1);
  });
  stage.addEventListener("wheel", event => {
    event.preventDefault();
    zoom(event.deltaY < 0 ? 1.15 : 1 / 1.15);
  }, {passive:false});
  stage.addEventListener("pointerdown", event => {
    if (event.button !== 0) return;
    stage.setPointerCapture(event.pointerId);
    drag = [event.clientX - dx, event.clientY - dy];
  });
  stage.addEventListener("pointermove", event => {
    if (!stage.hasPointerCapture(event.pointerId)) return;
    dx = event.clientX - drag[0];
    dy = event.clientY - drag[1];
    transform();
  });

  heading.addEventListener("pointerdown", event => {
    if (event.button !== 0 || event.target.closest("button")) return;
    const bounds = panel.getBoundingClientRect();
    heading.setPointerCapture(event.pointerId);
    drag = [event.clientX - bounds.x, event.clientY - bounds.y];
  });
  heading.addEventListener("pointermove", event => {
    if (!heading.hasPointerCapture(event.pointerId)) return;
    place(event.clientX - drag[0], event.clientY - drag[1], panel.offsetWidth, panel.offsetHeight);
  });
  heading.addEventListener("lostpointercapture", savePosition);
  window.addEventListener("resize", () => {
    if (!page && visible()) place(panel.offsetLeft, panel.offsetTop, panel.offsetWidth, panel.offsetHeight);
  });
  new ResizeObserver(() => {
    if (page || !visible()) return;
    if (panel.offsetLeft + panel.offsetWidth > innerWidth - 8 || panel.offsetTop + panel.offsetHeight > innerHeight - 8)
      place(panel.offsetLeft, panel.offsetTop, panel.offsetWidth, panel.offsetHeight);
    savePosition();
  }).observe(panel);
  document.addEventListener("pointerdown", event => {
    if (!page && !pinned && visible() && !panel.contains(event.target) &&
        !event.target.closest("dialog, [data-history-window], #all-wt-messages")) close();
  });
  document.addEventListener("keydown", event => {
    if (!visible() || event.key !== "Escape" || event.isComposing || event.defaultPrevented ||
        event.target.closest("dialog") !== panel.closest("dialog")) return;
    if (event.target === query && query.value || page && !$(".wt-targets", content)) return;
    event.preventDefault();
    if ($(".wt-targets", content)) $(".wt-targets", content).remove();
    else close(true);
  });
  document.addEventListener("close", event => {
    if (panel.parentElement === event.target) document.body.append(panel);
  }, true);
  $("#language").addEventListener("change", () => {
    if (!visible()) return;
    const observer = new MutationObserver(() => { observer.disconnect(); layout(threaded); drawConversations(); chat.translate(); load(true); });
    observer.observe(action("scope"), {childList:true});
  });
  return {open, route, sync, refreshLogos, flushDraft:chat.flushDraft};
})();
