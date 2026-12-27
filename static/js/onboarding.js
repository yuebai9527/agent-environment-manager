// First use and re-entry share the normal node, profile and terminal APIs.
const setupGuide = (() => {
  const dialog = $("#guide"), content = $("#guide-content"), actions = $("#guide-actions");
  const status = $("#guide-message"), form = $("form",dialog), esc = escapeHtml;
  const api = (operation, data = {}) => request("onboarding",{operation,...data});
  const files = (operation, data = {}) => request("agent-environment",{operation,...data});
  const button = (id,label,primary=false) => `<button type="button" class="${primary?"primary":"secondary"}" data-g="${id}">${t(label)}</button>`;
  const field = (name,value) => `<div class="g-field"><span>${t(name)}</span><strong>${value}</strong></div>`;
  const text = (name,value) => field(name,esc(value || "—"));
  const flag = node => node ? nodeAddressHtml(node,node.host) : "";
  const cmds = {codex:"codex",claude:"claude",antigravity:"agy",gemini:"gemini"};
  const key = () => "agent-setup:v1:"+state.configPath;
  const refreshState = () => refresh({includeBrowser:false});
  const entries = () => state.entries.filter(e=>e.launchKey && e.socksPort && e.httpPort);
  const active = () => entries().find(e=>e.launchKey===draft.entryKey);
  const node = () => state.nodes.find(n=>n.id===active()?.nodeId);
  const profile = () => state.agentEnvironments.find(e=>e.id===draft.env);
  const options = (list,value) => list.map(([id,name]) => `<option value="${esc(id)}" ${value===id?"selected":""}>${esc(name)}</option>`).join("");
  let draft, inventory, stage, pending = false, back, submit, exportPlan;
  function message(value="", error=false) {
    status.textContent=value;
    status.classList.toggle("bad",error);
  }
  function fail(code) { throw Object.assign(new Error(t(code)),{guide:true}); }
  async function perform(fn) {
    if (pending) return;
    pending=true; message(t("loading")); dialog.setAttribute("aria-busy","true");
    content.inert=actions.inert=true;
    try {
      await fn();
      message();
    } catch (error) {
      message(error.guide ? error.message : errorText(error),true);
    } finally {
      content.inert=actions.inert=false; pending=false; dialog.removeAttribute("aria-busy");
      if(dialog.open) {
        $$(".test-exit-flag",dialog).forEach(positionExitFlag);
        $("[data-focus]",content)?.focus({preventScroll:true});
      }
    }
  }
  function remember(){
    if(!draft || draft.only || !["network","environment","project"].includes(stage))return;
    const {entryKey,env,mode}=draft;
    localStorage.setItem(key(),JSON.stringify({entryKey,env,mode}));
  }
  function close(finished=false) {
    if (stage!=="export" && stage!=="done") {
      if (finished || stage==="welcome") localStorage.setItem(key(),"done");
      else remember();
      if (state.handoff && (finished || stage==="welcome")) {
        api("dismiss").catch(()=>{}); state.handoff=false;
      }
    }
    dialog.close(); content.replaceChildren(); draft=null;
  }
  function frame(name,title,html,next,action,previous,extra="") {
    stage=name; back=previous; submit=action;
    remember();
    $("#guide-title").textContent=t(title);
    const steps=["network","environment","project"];
    const pos=steps.indexOf(name);
    $("#guide-progress").innerHTML=pos<0 || draft?.only ? "" :
      ["guideNetwork","guideProfile","guideLaunch"].map((label,i)=>
        `<span class="${i===pos?"current":i<pos?"passed":""}">${i+1} · ${t(label)}</span>`).join("");
    content.innerHTML=html;
    actions.innerHTML=(previous?button("back","guideBack"):"")+extra+'<span></span>'+
      (action?`<button type="submit" class="primary" id="guide-go">${t(next)}</button>`:"");
  }
  function missing(agent) {
    if (inventory.installed[agent]) return "";
    return `<div class="g-hint">${t("guideNoCli")} <a href="${language==="en"?"/help/en":"/help"}#install" target="_blank" rel="noopener">${t("guideInstall")}</a> ${button("rescan","guideCheck")}</div>`;
  }
  async function welcome() {
    const agents=Object.keys(cmds).map(a=>`<span>${agentLogo(a)}${esc(AGENT_NAMES[a])}<small class="${inventory.installed[a]?"ok":""}">${t(inventory.installed[a]?"guideInstalled":"guideMissing")}</small></span>`).join("");
    const choice=(which,glyph,title,desc)=>`<button type="button" class="g-choice" data-g="${which}">${icon(glyph)}<b>${t(title)}</b><small>${t(desc)}</small></button>`;
    frame("welcome","title",`<h2>${t("guidePick")}</h2><p>${t("guideDesc")}</p>
      <div class="g-choices">${choice("new","plus","guideNew","guideNewDesc")}${choice("existing","folder","guideOld","guideOldDesc")}</div>
      <div class="g-installed">${agents}</div>
      <p>${t("guideCore")} · ${state.coreAvailable?"Xray ✓":t("guideMissing")}　${t("guideFound",{n:inventory.profiles.length})}</p>`,
      null,null,null,button("skip","guideSkip")+button("backups","backups")+button("rescan","guideCheck"));
  }

  async function network() {
    if(!active()) draft.entryKey=entries()[0]?.launchKey || "";
    const adding=!active() || draft.add;
    const select=entries().length?`<select id="g-entry" aria-label="${t("termNode")}">${options([
      ...entries().map(e=>{const n=state.nodes.find(n=>n.id===e.nodeId);return [e.launchKey,[n.host,n.note].filter(Boolean).join(" · ")]}),
      ["","＋ "+t("addNode")]],adding?"":draft.entryKey)}</select>`:"";
    let upstream="";
    if (!state.nodes.length || !state.coreAvailable || draft.firstNode) {
      const current=state.upstreamSettings;
      if(!draft.candidates) {
        const result=await request("upstream",{operation:"detect"}).catch(()=>({candidates:[]}));
        draft.candidates=result.candidates.sort((a,b)=>Number([10808,7897].includes(b.port))-Number([10808,7897].includes(a.port)));
      }
      const names=draft.candidates.map((c,i)=>[String(i),c.name+" · "+hostPort(c.host,c.port)]);
      const automatic=current?.host?"current":names.length?"0":"direct";
      const routes=[...(current?.host?[["current",t("guideCurrent")]]:[]),...names,["direct",t("upstreamDirect")]];
      if (!draft.route) draft.route=automatic;
      const best=routes.find(([id])=>id===automatic);
      best[1]=t("guideAuto")+" · "+best[1];
      upstream=`<label>${t("guideVia")}<select id="g-via">${options(routes,draft.route)}</select></label>
        <small>${t("guideViaHint")}</small>
        <div class="g-line"><code>${esc(draft.core || state.corePath)}</code>${button("core","guideManual")}</div>`;
    }
    const restart=adding || state.status.pending || !state.status.ready || !state.coreAvailable || !!draft.firstNode;
    frame("network","guideNetwork",`<p>${t("guideNodeHint")}</p>${select}
      ${adding?`<input id="g-line" data-focus autocomplete="off" spellcheck="false" placeholder="${t("guideNodeLine")}" value="${esc(draft.line||"")}">
        <input id="g-note" placeholder="${t("guideNote")}" value="${esc(draft.note||"")}" maxlength="240">`:
        `<div class="g-line"><strong>${flag(node())}</strong>${button("edit","guideEditNode")}</div>`}
      ${upstream}
      ${restart?`<div class="g-hint">${t("guideChanges")}</div>`:""}`,
      restart?"guideApply":"test",connect,welcome);
    if ($("#g-entry")) $("#g-entry").onchange=e=>{
      draft.entryKey=e.target.value;draft.add=!draft.entryKey;perform(network);
    };
    if ($("#g-via")) $("#g-via").onchange=e=>draft.route=e.target.value;
    if(adding){
      $("#g-line").oninput=e=>draft.line=e.target.value;
      $("#g-note").oninput=e=>draft.note=e.target.value;
    }
  }
  async function connect() {
    const line=$("#g-line")?.value.trim();
    const credentials=line!==undefined?await request("parse",{line:/^[^:]+:\d+$/.test(line)?line+"::":line}):null;
    if($("#g-via")){
      const route=draft.route, target=route==="current"?state.upstreamSettings:draft.candidates[Number(route)];
      await request("upstream",{operation:"save",core:draft.core||state.corePath,direct:route==="direct",host:target?.host,port:target?.port});
      await refreshState();
    }
    if(credentials) {
      const previous=new Set(entries().map(e=>e.launchKey));
      draft.firstNode=!state.nodes.length;
      await request("save-node",{...credentials,note:draft.note||"",createSocks:false,createTerminal:true});
      delete draft.line;delete draft.note;draft.add=false;
      await refreshState();
      draft.entryKey=entries().find(e=>!previous.has(e.launchKey))?.launchKey;
      await network();
    }
    if(!active())fail("guideInvalid");
    if(state.status.pending || !state.status.ready){
      if((await request("task-status",{})).waiting.length)fail("guideWait");
      await request("apply",{});
      await refreshState();
    }
    message(t("guideTesting"));
    const {display}=await request("test",{id:active().id,record:true});
    acceptNodeDisplay(display); refreshNodeTests();
    const test=display.tests[active().id];
    if(!test?.result?.SOCKS?.ok || !test.result.HTTP?.ok) {
      await network();
      if(test?.error)throw test.error;
      fail("guideFailed");
    }
    draft.firstNode=false;
    draft.verified=state.configRevision;
    draft.exit=test.result.SOCKS.ip;
    if(draft.env && profile()?.available && draft.mode==="resume")return project();
    return environment();
  }
  function summary() {
    if(!active() || !draft.exit)return "";
    return `<div class="g-summary"><b>✓ ${t("guideGood")}</b> ${flag(node())} ${draft.exit!==node().host?" → "+esc(draft.exit):""}</div>`;
  }
  function catalog() {
    const profiles=new Map();
    for(const env of state.agentEnvironments)
      if(env.available && cmds[env.agent] && (env.agent!=="antigravity" || env.directoryExists || inventory.installed.antigravity))
        profiles.set(env.id,{...env,registered:true});
    for(const env of [...inventory.profiles,...draft.extra]) {
      if(cmds[env.agent] && ![...profiles.values()].some(e=>e.home.toLowerCase()===env.home.toLowerCase()))
        profiles.set(env.id||env.home,env);
    }
    return [...profiles.values()];
  }
  async function environment() {
    const creating=draft.mode==="new";
    const prior=draft.only?null:network;
    if(creating) {
      const agents=Object.keys(cmds);
      const agent=draft.agent||agents.find(a=>inventory.installed[a])||"codex";
      draft.agent=agent;
      const fixed=agent==="antigravity";
      const directory=fixed?environmentDirectory(state.agentEnvironments.find(e=>e.agent===agent)):
        (await files("preview-create",{agent,parent:draft.parent})).home;
      frame("environment","guideProfile",summary()+`<div class="g-installed g-agents">${agents.map(a=>
        `<button type="button" data-g="agent" data-agent="${a}" aria-pressed="${a===agent}">${agentLogo(a)}${esc(AGENT_NAMES[a])}</button>`).join("")}</div>
        <p>${t(fixed?"guideDefault":"guideSeparate")}</p>
        <div class="g-line"><code>${esc(directory)}</code>${fixed?"":button("parent","chooseParentFolder")}</div>${missing(agent)}`,
        fixed?"guideNext":"createEnvironment",async()=>{
          if(fixed) draft.env=state.agentEnvironments.find(e=>e.agent===agent).id;
          else {
            draft.env=(await files("create",{agent,parent:draft.parent,expectedHome:directory})).id;
            await refreshState();
          }
          draft.checked=new Set([draft.env]); draft.mode="existing";draft.fresh=true;
          await project();
        },prior);
      $("#guide-go").disabled=!inventory.installed[agent];
      return;
    }
    const list=catalog().filter(e=>!draft.only||!e.registered);
    if(!draft.checked) {
      const suggested=inventory.handoff;
      const item=list.find(e=>suggested.home && e.home.toLowerCase()===suggested.home.toLowerCase())||
        list.find(e=>e.id===draft.env)||list.find(e=>e.agent===suggested.agent)||list.find(e=>!e.registered)||list[0];
      draft.checked=new Set(item && !draft.only?[item.id||item.home]:[]);
    }
    const row=(e,i)=>`<label class="g-item"><input type="checkbox" data-idx="${i}" ${draft.checked.has(e.id||e.home)?"checked":""}>
      ${agentLogo(e.agent)}<span><b>${esc(AGENT_NAMES[e.agent])} · ${esc(environmentName(e))}</b>
      <small dir="ltr">${esc(environmentDirectory(e))}</small></span>
      <small>${e.registered?t("guideRegistered"):""}</small></label>`;
    frame("environment",draft.only?"guideDiscover":"guideProfile",summary()+`<p>${t("guideKeep")}</p>
      <b>${t(list.length?"guideChoose":"guideRegisterMore")}</b><div class="g-items">${list.map(row).join("")}</div>
      <div class="g-links">${button("folder","chooseEnvironmentDirectory")}${button("bat","importAgentBat")}${button("rescan","guideCheck")}</div>`,
      draft.only?"confirmEnvironmentRegistration":"guideNext",async()=>{
        const selected=list.filter(e=>draft.checked.has(e.id||e.home));
        if(!selected.length)fail("guidePickOne");
        const profiles=selected.filter(e=>!e.registered);
        if(profiles.length){
          await api("register",{profiles:profiles.map(({home,agent})=>({home,agent}))});
          await refreshState();
        }
        if(draft.only){close();toast(t("guideSaved"));return;}
        const ids=selected.map(e=>state.agentEnvironments.find(r=>r.home.toLowerCase()===e.home.toLowerCase()&&r.agent===e.agent)?.id);
        draft.checked=new Set(ids); draft.env=ids.includes(draft.env)?draft.env:ids[0];
        draft.fresh=false;
        await project();
      },prior);
    const checkSelection=()=>{
      $("#guide-go").disabled=!list.some(e=>draft.checked.has(e.id||e.home));
      const mustSave=list.some(e=>!e.registered && draft.checked.has(e.id||e.home));
      $("#guide-go").textContent=t(mustSave||draft.only?"confirmEnvironmentRegistration":"guideNext");
    };
    checkSelection();
    for(const input of $$("[data-idx]",content)){
      input.onchange=()=>{
        const item=list[input.dataset.idx],key=item.id||item.home;
        if(input.checked) draft.checked.add(key); else draft.checked.delete(key);
        checkSelection();
      };
    }
  }
  async function project() {
    const env=profile();
    if(!env?.available || !cmds[env.agent])fail("guidePickOne");
    const available=state.agentEnvironments.filter(e=>e.available && cmds[e.agent]);
    const suggestion=inventory.handoff;
    const suggested=suggestion.agent===env.agent && (!suggestion.home || env.home.toLowerCase()===suggestion.home.toLowerCase());
    const result=draft.fresh||!env.directoryExists?{sessions:[]}:await api("sessions",{environmentId:env.id});
    const history=result.sessions;
    let selected=history.find(s=>s.sid===(draft.sid??(suggested?suggestion.sid:"")));
    const initial=selected?.cwd||draft.cwd||(suggested?suggestion.cwd:"")||history[0]?.cwd||"";
    frame("project","guideProject",summary()+`
      <label class="g-active">${agentLogo(env.agent)}<select id="g-environment" aria-label="${t("guideSelect")}">
      ${options(available.map(e=>[e.id,AGENT_NAMES[e.agent]+" · "+environmentName(e)+"　"+environmentDirectory(e)]),env.id)}</select></label>
      ${suggested?`<small>${t("guideHandoff")}</small>`:""}
      ${history.length?`<input id="g-query" type="search" placeholder="${t("guideSearch")}">
      <div class="g-items" id="g-sessions"></div>`:draft.fresh?"":`<small>${t("guideNoSession")}</small>`}
      <div class="g-line"><input id="g-cwd" dir="ltr" value="${esc(initial)}" placeholder="${t("guidePath")}" aria-label="${t("termCwd")}">${button("cwd","termBrowse")}</div>
      <small id="g-folder-plan"></small>
      <input id="g-alias" value="${esc(draft.alias||"")}" maxlength="80" placeholder="${t("guideAlias")}">
      <div id="g-command"></div>${missing(env.agent)}`,
      "guideLaunch",launch,draft.mode==="resume"?network:environment);
    const folder=$("#g-cwd"), alias=$("#g-alias"), search=$("#g-query"), go=$("#guide-go");
    let checked=null, ticket=0, timer;
    function showSessions(){
      if(!search)return;
      const query=search.value.toLowerCase().trim();
      const rows=history.filter(s=>[s.cwd,s.title,s.sid].join(" ").toLowerCase().includes(query));
      $("#g-sessions").innerHTML=`<button class="g-item" type="button" data-session="" aria-pressed="${!selected}">${icon("plus")}${t("guideNewSession")}</button>`+
        rows.map(s=>`<button type="button" class="g-item" data-session="${esc(s.sid)}" aria-pressed="${selected===s}">${icon("clock")}
          <span><b>${esc(s.title)}</b><small>${esc(s.cwd||s.sid)}</small></span><small>${esc(new Date(s.updated).toLocaleDateString())}</small></button>`).join("")+
          (rows.length?"":`<small>${t("guideNone")}</small>`);
    }
    async function check(){
      const id=++ticket;
      const path=folder.value.trim();
      checked=null;go.disabled=true;
      if(!path){$("#g-folder-plan").textContent=t("guidePath");return;}
      try{
        const result=await request("terminal",{operation:"check-cwd",cwd:path});
        if(id!==ticket||!folder.isConnected)return;
        checked=result;
        $("#g-folder-plan").textContent=result.exists?"":t("guideCreateDir")+" · "+result.path;
        go.disabled=!inventory.installed[env.agent] || (!!selected && selected.activity!=="free");
      }catch(error){if(id===ticket && folder.isConnected)$("#g-folder-plan").textContent=errorText(error);}
    }
    async function inspect(){
      showSessions();
      draft.sid=selected?.sid||"";
      folder.readOnly=!!selected?.cwd;
      $('[data-g="cwd"]',content).disabled=folder.readOnly;
      if(selected?.cwd)folder.value=selected.cwd;
      go.disabled=true;
      const cmd=cmds[env.agent]+(selected?" "+(env.agent==="codex"?"resume":"--resume")+" "+selected.sid:"");
      $("#g-command").innerHTML=text("guideCommand",cmd);
      if(selected){
        selected.activity=(await api("activity",{environmentId:env.id,sid:selected.sid})).state;
        if(selected.activity!=="free")$("#g-command").innerHTML+=`<div class="g-hint">${t(selected.activity==="active"?"guideBusy":"guideUnknown")} ${button("retry","guideCheck")}</div>`;
        else $("#g-command").innerHTML+=`<small class="ok">${t("guideReady")}</small>`;
      } else $("#g-command").innerHTML+=`<small>${t("guideSignIn")}</small>`;
      draft.cwd=folder.value;
      await check();
    }
    async function launch(){
      if(go.disabled || !checked || !active())return;
      if(draft.verified!==state.configRevision || state.status.pending)return network();
      const path=checked.path;
      const label=alias.value.trim()||path.split(/[\\/]/).filter(Boolean).pop()?.slice(0,80)||"";
      await terminalDesk.start({entryKey:draft.entryKey,environmentId:env.id,cwd:path,createDirectory:!checked.exists,
        startAgent:true,sid:selected?.sid||"",revision:state.revision,alias:label});
      close(true);
    }
    $("#g-environment").onchange=e=>{
      draft.env=e.target.value;draft.fresh=false;draft.sid="";draft.cwd="";
      perform(project);
    };
    if(search){
      search.oninput=showSessions;
      $("#g-sessions").onclick=e=>{
        const btn=e.target.closest("[data-session]");
        if(!btn)return;
        selected=history.find(s=>s.sid===btn.dataset.session);
        perform(inspect);
      };
    }
    folder.oninput=()=>{
      draft.cwd=folder.value;go.disabled=true;ticket++;
      clearTimeout(timer);timer=setTimeout(check,180);
    };
    alias.oninput=()=>draft.alias=alias.value;
    draft.recheck=inspect;
    await inspect();
    if(selected) $('[aria-pressed="true"]',$("#g-sessions"))?.scrollIntoView({block:"nearest"});
  }
  async function addSource(mode) {
    const {path}=await files("pick-folder",{mode,language});
    if(!path)return;
    if(mode==="parent"){draft.parent=path;return environment();}
    const info=await files("inspect",{source:mode==="bat"?"bat":"directory",path});
    if(!cmds[info.agent])fail("guidePickOne");
    const prior=catalog().find(e=>e.home.toLowerCase()===info.home.toLowerCase());
    if(!prior)draft.extra.push(info);
    draft.checked.add(prior?.id||info.home);
    await environment();
  }
  async function open(mode) {
    if(dialog.open)return;
    draft={mode,extra:[],parent:state.profileBase,only:mode==="discover"};
    if(mode==="resume"){
      draft.entryKey=$("#term-node").value;
      draft.env=$("#term-environment").value;
      draft.cwd=$("#term-cwd").value;
      $("#term-picker").close();
    }
    dialog.showModal();
    await perform(async()=>{
      inventory=await api("discover");
      if(mode==="discover")return environment();
      if(mode==="continue" && !inventory.handoff.agent) {
        const saved=JSON.parse(localStorage.getItem(key()));
        draft.entryKey=saved.entryKey;draft.env=saved.env;
        draft.mode=profile()?.available?"resume":saved.mode;
        return network();
      }
      if(mode==="resume"||inventory.handoff.agent) {
        if(mode!=="resume")draft.mode="existing";
        return network();
      }
      return welcome();
    });
  }
  async function exportBat(id){
    const plan=await api("export-preview",{id});
    const n=state.nodes.find(n=>n.host===plan.host);
    const command=plan.arguments||plan.startAgent?[cmds[plan.agent],plan.arguments].filter(Boolean).join(" "):t("termNoArgs");
    exportPlan={id,preview:plan.preview,revision:state.revision};
    frame("export","exportBat",`<p>${t("exportInfo")}</p>
      ${field("termNode",flag(n)||esc(plan.host))}
      ${field("termEnv",agentLogo(plan.agent)+esc(plan.home))}
      ${text("termCwd",plan.cwd)}${text("termArgs",command)}
      ${plan.arguments?`<div class="g-hint">${t("exportArgs")}</div>`:""}
      ${text("exportTarget",plan.path)}`,"exportBat",async()=>{
        const saved=await api("export",exportPlan);
        frame("done","exportDone",text("exportTarget",saved.path),"close",()=>close(),null,button("show","exportShow"));
      },null,button("skip","cancel"));
    message();dialog.showModal();
    $$(".test-exit-flag",dialog).forEach(positionExitFlag);
  }
  function init(){
    document.addEventListener("click",e=>{
      const target=e.target.closest("[data-guide]");
      if(target)open(target.dataset.guide);
    });
    $("#guide-exit").onclick=()=>{if(!pending)close();};
    dialog.oncancel=e=>{e.preventDefault();if(!pending)close();};
    form.onsubmit=e=>{e.preventDefault();if(submit)perform(submit);};
    form.onclick=e=>{
      const btn=e.target.closest("[data-g]");
      if(!btn)return;
      const op=btn.dataset.g;
      perform(async()=>{
        if(op==="skip")return close();
        if(op==="show")return request("open-folder",{folder:"agent-scripts"});
        if(op==="back")return back();
        if(op==="backups"){close();$('[data-tab="backups"]').click();return;}
        if(op==="new"||op==="existing"){
          draft.mode=op;draft.checked=null;draft.sid=undefined;draft.fresh=false;
          return network();
        }
        if(op==="agent"){draft.agent=btn.dataset.agent;return environment();}
        if(op==="parent"||op==="folder"||op==="bat")return addSource(op==="folder"?"register":op);
        if(op==="edit"){
          const id=node().id;
          $("#node-dialog").addEventListener("close",()=>perform(network),{once:true});
          return openNode(id);
        }
        if(op==="retry")return draft.recheck();
        if(op==="core"){
          const result=await request("upstream",{operation:"pick-core",language});
          if(result.path){draft.core=result.path;await network();}
        }
        if(op==="cwd"){
          const result=await request("terminal",{operation:"pick-cwd",cwd:$("#g-cwd").value,english:language==="en"});
          if(result.path){$("#g-cwd").value=result.path;await draft.recheck();}
        }
        if(op==="rescan"){
          inventory=await api("discover");
          return stage==="project"?project():stage==="environment"?environment():welcome();
        }
      });
    };
    const saved=localStorage.getItem(key());
    if(state.handoff)open("welcome");
    else if(tab==="terminals" && saved?.startsWith("{"))open("continue");
    else if(tab==="terminals" && !state.nodes.length && !saved)open("welcome");
  }
  return {init, exportBat};
})();
