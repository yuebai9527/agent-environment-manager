"use strict";

// The native editor and this one share the same SQLite draft. All asynchronous
// operations capture a specific draft, never the window selected at completion.
function createWtChat({call, row, nameOf, logoSlot, preview, sent, redraw, pinBottom}) {
  const editor = $("#wt-compose"), text = $("#wt-text"), feedback = $("#wt-chat-feedback");
  const alert = $("#wt-compose-alert"), strip = $("#wt-draft-images"), off = $("#wt-compose-off");
  const button = action => $('[data-chat="' + action + '"]', editor);
  const drafts = new Map();
  let active, stateKey, pathsKey, loading, waitingTimer;

  function notice(d, error) {
    d.error = error;
    if (d === active) update();
  }
  function grow() {
    if (!active) return;
    pinBottom(() => {
      text.style.height = "auto";
      text.style.height = text.scrollHeight + "px";
    });
  }
  function update() {
    const d = active;
    if (!d) return;
    const locked = d.busy || d.delivering || !d.ready || d.closed || d.composing;
    text.readOnly = !!locked;
    text.disabled = d.closed || d.composing;
    button("files").disabled = button("paste").disabled = !!locked;
    const length = Array.from(d.text).length;
    button("send").disabled = !!(locked || !d.text.trim() || length > 4000);
    const waiting = d.waiting && d.waiting.until > Date.now();
    feedback.classList.toggle("is-waiting", !!waiting && !d.busy && !d.dirty);
    feedback.classList.toggle("is-limit", length > 4000);
    feedback.textContent = d.busy ? t(d.busy) : d.delivering ? t("wtSending") : length > 4000 ? length + " / 4000" :
      d.dirty ? t("wtSaving") : waiting ? t(d.waiting.matched ? "wtMatch.waiting" : "wtStatus.sent") :
      length ? t("wtDraftSaved") : t("wtKeys");
    alert.classList.toggle("hidden", !d.error);
    $("span", alert).textContent = d.error ? (typeof d.error === "string" ? d.error : errorText(d.error)) : "";
    button("reload").classList.toggle("hidden", !d.error || d.error.code !== "chat_conflict" && d.ready);
    clearTimeout(waitingTimer);
    if (waiting) waitingTimer = setTimeout(update, d.waiting.until - Date.now() + 10);
  }
  function showImages(d, paths) {
    if (d !== active) return;
    const key = JSON.stringify([d.id, paths]);
    if (pathsKey === key) return;
    pathsKey = key;
    pinBottom(() => {
      strip.replaceChildren();
      for (const path of paths) {
        const tile = document.createElement("div");
        tile.innerHTML = '<button type="button"' + tooltipAttributes(path) + '><img alt="' +
          escapeHtml(path.split(/[\\/]/).pop()) + '"></button><button class="icon-button" type="button"' +
          tooltipAttributes(t("wtRemoveImage")) + ' aria-label="' + escapeHtml(t("wtRemoveImage")) + '">' +
          icon("close") + '</button>';
        strip.append(tile);
        const image = $("img", tile);
        call("draft-image", {window:d.id, path}, undefined, true).then(blob => {
          if (!image.isConnected) return;
          const reader = new FileReader();
          reader.onload = () => { image.src = reader.result; };
          reader.readAsDataURL(blob);
        }).catch(() => { image.alt = t("wtImageMissing"); });
        tile.firstElementChild.onclick = () => preview(d.id, paths, path);
        tile.lastElementChild.onclick = () => {
          if (d !== active || text.readOnly) return;
          const value = ['"' + path + '"', "'" + path + "'", path].find(token => text.value.includes(token));
          if (!value) return;
          const index = text.value.indexOf(value);
          text.setRangeText("", index, index + value.length, "end");
          changed();
          text.focus();
        };
      }
    });
  }
  function coordinates() {
    const lines = text.value.slice(0, text.selectionStart).split("\n");
    return lines.length + "." + Array.from(lines.at(-1)).length;
  }
  function install(d, result) {
    d.text = d.saved = result.text;
    d.revision = result.revision;
    d.token = result.token;
    d.caret = result.caret;
    d.dirty = false;
    d.ready = !!result.token;
    if (active !== d) return;
    text.value = result.text;
    const [line, col] = result.caret.split(".").map(Number), lines = text.value.split("\n");
    const offset = lines.slice(0,line-1).reduce((n, s) => n+s.length+1, 0) +
      Array.from(lines[line-1] || "").slice(0,col).join("").length;
    text.setSelectionRange(offset, offset);
    showImages(d, result.images);
    grow();
    update();
  }
  async function flushDraft(id) {
    const d = drafts.get(id);
    if (!d) return;
    clearTimeout(d.delay);
    while (d.saving) await d.saving;
    if (!d.dirty) return;
    const value = d.text, caret = d.caret;
    const save = call("save-draft", {window:id, text:value, caret, revision:d.revision}).then(result => {
      d.saved = value;
      d.revision = result.revision;
      d.dirty = d.text !== value;
      if (d.error?.code === "chat_busy" || d.error?.code === "chat_conflict") d.error = null;
      if (!d.dirty) showImages(d, result.images);
    }).catch(error => {
      notice(d, error);
      throw error;
    }).finally(() => {
      d.saving = null;
      if (active === d) update();
    });
    d.saving = save;
    await save;
    if (d.dirty) await flushDraft(id);
  }
  function persist(d) {
    if (d?.dirty) flushDraft(d.id).catch(() => {});
  }
  function changed() {
    const d = active;
    if (!d || text.readOnly) return;
    d.text = text.value;
    d.caret = coordinates();
    d.dirty = true;
    clearTimeout(d.delay);
    d.delay = setTimeout(() => persist(d), 280);
    grow();
    update();
  }
  function read(d, refresh = false) {
    if (!d || d.busy || d.composing || d.closed) return;
    if (d.dirty || d.saving) {
      const job = flushDraft(d.id).then(() => {
        if (active === d && !d.dirty && !d.busy) return read(d);
      }).catch(() => {});
      loading = job;
      return job;
    }
    const start = d.text;
    const job = call("draft", {window:d.id}).then(result => {
      if (active !== d || loading !== job || d.dirty || d.busy || d.text !== start) return;
      if (refresh && result.revision === d.revision && d.ready && result.token === d.token) return;
      install(d, result);
    }).catch(error => {
      if (active === d && loading === job) notice(d, error);
    });
    loading = job;
    return job;
  }
  function translate() {
    text.placeholder = t("wtComposeHint");
    text.setAttribute("aria-label", t("wtComposeHint"));
    for (const [key, label] of [["files","wtFiles"],["paste","wtPaste"],["dismiss","close"]]) {
      button(key).dataset.tooltip = t(label);
      button(key).setAttribute("aria-label", t(label));
    }
    update();
  }
  function bind(id) {
    const target = row(id);
    const key = target ? [id, target.closed, target.composing, target.started].join("/") : "";
    if (active && active.id === id && target) {
      $("#wt-target-name strong").textContent = target.alias || target.title;
      $("#wt-target-name").dataset.tooltip = nameOf(target);
      if (key === stateKey && active.delivering !== !!target.delivering) {
        active.delivering = !!target.delivering;
        if (!active.delivering && !active.busy) read(active, true);
        update();
      }
    }
    if (key === stateKey) return;
    stateKey = key;
    persist(active);
    active = loading = null;
    editor.classList.toggle("hidden", !target);
    strip.replaceChildren();
    pathsKey = null;
    text.value = "";
    text.disabled = true;
    if (!target) return;
    if (!drafts.has(id)) drafts.set(id, {id, text:"", saved:"", caret:"1.0"});
    const d = active = drafts.get(id);
    d.closed = !!target.closed;
    d.composing = !!target.composing;
    d.delivering = !!target.delivering;
    const disabled = d.closed || d.composing;
    off.classList.toggle("hidden", !disabled);
    $("#wt-compose-on").classList.toggle("hidden", disabled);
    $("span", off).textContent = t(d.closed ? "wtOffline" : "wtEditingElsewhere");
    button("restore").classList.toggle("hidden", !d.closed);
    $("#wt-target-name").innerHTML = logoSlot(id) + "<strong>" + escapeHtml(target.alias || target.title) + "</strong>";
    $("#wt-target-name").dataset.tooltip = nameOf(target);
    translate();
    if (!d.busy && !d.dirty) d.ready = false;
    text.value = d.text;
    update();
    grow();
    if (!disabled) read(d);
  }
  function insert(value, start, end, separate = false) {
    if (separate && text.value.slice(start-1,start).trim()) value = " " + value;
    if (separate && text.value.slice(end,end+1).trim()) value += " ";
    text.setRangeText(value, start, end, "end");
    changed();
    text.focus({preventScroll:true});
  }
  async function append(id, value) {
    const d = active;
    if (d?.id !== id) return;
    await loading;
    if (d !== active) return;
    if (!d.ready || text.readOnly) return notice(d, t("error.chat_busy"));
    if (text.value !== value) insert((text.value ? "\n" : "") + value, text.value.length, text.value.length);
    text.focus({preventScroll:true});
  }
  async function attach(pick) {
    const d = active;
    if (!d || text.readOnly) return;
    const start = text.selectionStart, end = text.selectionEnd;
    d.busy = "loading";
    update();
    try {
      const {paths} = await call(pick ? "pick-files" : "paste-files", {
        window:d.id, token:d.token, english:language === "en"
      });
      if (active !== d || !paths.length || d.closed || d.composing) return;
      d.busy = "";
      update();
      insert(paths.map(path => /\s/.test(path) ? '"' + path + '"' : path).join(" "), start, end, true);
      await flushDraft(d.id);
    } catch (error) { notice(d, error); }
    finally {
      d.busy = "";
      if (active === d) { update(); text.focus({preventScroll:true}); }
    }
  }
  async function send() {
    const d = active;
    if (!d || text.readOnly || button("send").disabled) return;
    const value = d.text;
    const token = d.token;
    const background = ["codex","claude","antigravity"].includes(row(d.id)?.agent);
    d.busy = "wtSending";
    d.error = null;
    update();
    let requested = false;
    try {
      await flushDraft(d.id);
      // A send belongs to the original window even if the user switches chats
      // while the draft is being persisted. Legacy foreground sends stay local.
      if ((!background && active !== d) || d.closed || d.composing || d.text !== value || d.token !== token) return;
      requested = true;
      const result = await call("send", {window:d.id, token, text:value});
      if (result.status === "sent") {
        d.text = d.saved = "";
        d.dirty = false;
        d.ready = false;
        d.waiting = {id:result.id, until:Date.now()+180000};
        if (active === d) { text.value = ""; showImages(d, []); grow(); }
      } else {
        d.error = t(result.status === "failed" ?
          (result.background ? "wtBackgroundFailed" : "wtSendFailed") : "error.chat_uncertain");
      }
      sent(d.id, result);
    } catch (error) {
      d.error = requested && !error.code ? t("error.chat_uncertain") : error;
    } finally {
      d.busy = "";
      if (active === d && !d.ready) await read(d);
      update();
      if (active === d && !d.closed && !d.composing && !document.querySelector("dialog[open]:not(:has(#wt-history))"))
        text.focus({preventScroll:true});
      else if (d.error && active !== d) toast(nameOf(row(d.id)) + " · " +
        (typeof d.error === "string" ? d.error : errorText(d.error)), true);
      redraw();
    }
  }
  function replies(items) {
    const d = active;
    if (!d?.waiting) return;
    const item = items.find(item => item.id === d.waiting.id);
    if (!item) return;
    if (item.reply) d.waiting = null;
    else d.waiting.matched = item.matchState === "waiting";
    update();
  }
  let editorWidth = 0;
  new ResizeObserver(() => {
    if (text.clientWidth && text.clientWidth !== editorWidth) {
      editorWidth = text.clientWidth;
      grow();
    }
  }).observe(text);
  text.addEventListener("input", changed);
  text.addEventListener("keydown", event => {
    if (event.key !== "Enter" || event.isComposing || event.keyCode === 229 || event.shiftKey) return;
    event.preventDefault();
    if (!event.repeat) send();
  });
  text.addEventListener("paste", event => {
    if (event.clipboardData?.files.length || event.clipboardData?.types.includes("Files")) {
      event.preventDefault();
      attach(false);
    }
  });
  text.addEventListener("blur", () => persist(active));
  window.addEventListener("pagehide", () => persist(active));
  window.addEventListener("focus", () => read(active, true));
  button("send").onclick = send;
  button("files").onclick = () => attach(true);
  button("paste").onclick = () => attach(false);
  button("dismiss").onclick = () => notice(active, null);
  button("reload").onclick = () => {
    const d = active;
    function reload() {
      if (active !== d) return;
      d.dirty = false;
      d.error = null;
      read(d);
    }
    if (d.dirty) openAction(t("wtReloadDraft"), t("wtDiscardDraft"), reload, true, "wtReloadDraft");
    else reload();
  };
  button("restore").onclick = async () => {
    const d = active;
    button("restore").disabled = true;
    try {
      await request("agent-script", {operation:"restore-window", id:d.id});
      toast(t("agentWindowRestoring"));
    } catch (error) { notice(d, error); }
    finally { button("restore").disabled = false; }
  };
  return {bind, append, flushDraft, replies, translate};
}
