import {api, html, render, trusted, short, focusKey, restoreFocus} from "./helpers.mjs";
import {validationFormValues, syncValidationControls, syncCores} from "./validation.mjs";
import {icon} from "./icons.mjs";
import {searchFormValues, syncGeneratorControls} from "./search.mjs";
import {setModelCatalog, effortSelection, modelHelp} from "./models.mjs";
import {createMissionPoller} from "./mission-poll.mjs";
import {shell, empty, projectView, prepareView, preparedView, missionView, trialPane,
  resultsView, historyView, settingsView, eventsView, remoteMissionView} from "./views.mjs";

function syncFormControls(form) { syncGeneratorControls(form); syncValidationControls(form); }
// remoteMissionView returns a primitive string built with html`` (see views.mjs).
const remoteView = (mission,campaign) => trusted(remoteMissionView(mission,campaign));

const app = document.querySelector("#app");
const state = {info:null, projects:[], campaigns:[], project:null, campaign:null, prepared:null,
  uploads:[], uploadName:"", trial:null, source:null, tab:"tests", zoom:1, history:[], historyPage:1, historyPageSize:10,
  filter:"", query:"", attachmentRole:"statement", busy:false, dirty:false, drafts:new Map(),context:null, mission:null,
  connection:null, connectionTest:null};
let navigation = 0, selection = 0, notificationTimer, focusMain = false, eventsOpener = "show-events";
const remembered = key => { try { return localStorage.getItem(key); } catch { return null; } };
const remember = (key,value) => { try { localStorage.setItem(key,value); } catch { /* Optional. */ } };
function syncTheme() {
  const dark=document.documentElement.dataset.theme!=="light";
  document.querySelector('meta[name="theme-color"]').content=getComputedStyle(document.documentElement).getPropertyValue("--page").trim();
  const toggle=document.querySelector('[data-action="toggle-theme"]');
  if(!toggle) return;
  // The name is the visible label (also when narrow layouts hide it); the title describes the action.
  const label=dark?"Mode clair":"Mode sombre";
  toggle.setAttribute("aria-label",label); toggle.title=dark?"Passer au thème clair":"Passer au thème sombre";
  render(toggle,html`${icon(dark?"sun":"moon")}<span>${label}</span>`);
}
const reducedMotion = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
try {
  const saved=JSON.parse(remembered("forest.context"));
  if(saved&&["new","project","prepared","campaign","mission"].includes(saved.kind)&&typeof saved.id==="string") state.context=saved;
} catch { /* No saved selection. */ }
const context = (kind,id) => { state.context={kind,id}; remember("forest.context",JSON.stringify(state.context)); };
const notify = (message,error=false) => {
  const el=document.querySelector("#notice");
  el.textContent=message; el.className="notice visible"+(error?" error":"");
  clearTimeout(notificationTimer); notificationTimer=setTimeout(()=>el.classList.remove("visible"),6500);
};
const go = hash => { if(location.hash===hash) showRoute(); else location.hash=hash; };
const main = () => document.querySelector("#main");
const historyMarkup = () => historyView(state.history,state.filter,state.query,state.historyPage,state.historyPageSize);
const projectId = () => state.project?.id || remembered("forest.project");
const campaignId = () => state.context?.kind==="campaign"?state.context.id:
  state.context?null:remembered("forest.campaign")||state.campaigns[0]?.id;
const selectProject = value => { state.project=value; remember("forest.project",value.id); context("project",value.id); };
function effortOptions(model, wanted) {
  const field=document.querySelector("#effort-choice");
  const {values,value}=effortSelection(model,wanted,state.info.models);
  render(field,html`${values.map(v=>html`<option value="${v}">${v}</option>`)}`);
  field.value=value;
  document.querySelector("#model-help").textContent=modelHelp(model,state.info);
}

async function catalog() {
  [state.info,state.projects,state.campaigns]=await Promise.all([
    api("/info"),api("/projects"),api("/campaigns")]);
  setModelCatalog(state.info.models);
}

// Replacing the shell drops the focus: when it was in the app, the new page gets it, without a focus
// ring since main is not a control (the skip link still shows one, as before).
function landFocus() {
  if(focusMain&&!app.contains(document.activeElement)) main()?.focus({preventScroll:true,focusVisible:false});
  focusMain=false;
}
async function showRoute() {
  const token=++navigation; ++selection; state.dirty=false;
  focusMain||=app.contains(document.activeElement);
  let [,page="project",kind,id]=(location.hash||"#/project").split("/");
  if(!["project","prepare","mission","results","history","settings"].includes(page)) page="project";
  render(app,shell(page));
  syncTheme();
  render(main(),html`<div class="loading-state"><span class="spinner"></span>Chargement de votre espace…</div>`);
  try {
    await catalog();
    if(token!==navigation) return;
    let view,name="";
    if(page==="project") {
      if(kind==="new") { state.project=null; context("new",""); }
      else {
        const chosen=kind||projectId();
        if(chosen && state.projects.some(p=>p.id===chosen)) {
          const record=await api("/projects/"+chosen); if(token!==navigation) return; selectProject(record);
        }
        else state.project=null;
      }
      name=state.project?.name||"";
      view=projectView(state.project,state.uploads,state.projects,state.info);
    } else if(page==="prepare") {
      // A new browser remembers nothing: it opens the most recently updated project.
      const chosen=kind||projectId()||state.projects[0]?.id;
      if(chosen) {
        const record=await api("/projects/"+chosen); if(token!==navigation) return;
        selectProject(record); name=state.project.name;
        view=prepareView(state.project,state.info);
      } else view=empty("Commencez par votre projet","Déposez le code avant de préparer sa vérification.",
        html`<a class="button primary" href="#/project/new">Déposer un projet</a>`);
    } else if(page==="mission") {
      if(!kind&&state.context?.kind==="prepared") { kind="prepared"; id=state.context.id; }
      if(!kind&&state.context?.kind==="mission") { kind="run"; id=state.context.id; }
      if(kind==="run"&&id) {
        const mission=await api("/missions/"+id); if(token!==navigation) return;
        state.mission=mission; context("mission",id); name=mission.name; state.trial=null; state.zoom=1;
        state.campaign=mission.campaign_id?await api("/campaigns/"+mission.campaign_id):null;
        view=remoteView(mission,state.campaign);
      } else if(kind==="prepared"&&id) {
        const record=await api("/prepared/"+id); if(token!==navigation) return;
        state.prepared=record; name=state.prepared.name; context("prepared",id);
        view=preparedView(state.prepared,state.info);
      } else {
        const chosen=kind==="campaign"?id:campaignId();
        if(chosen) {
          const record=await api("/campaigns/"+chosen); if(token!==navigation) return;
          state.campaign=record;
          remember("forest.campaign",chosen); context("campaign",chosen); state.trial=null; state.source=null; state.zoom=1;
          name=state.campaign.name; view=missionView(state.campaign);
        } else view=empty("Aucune campagne lancée pour ce projet","Préparez son dossier, ou consultez une autre campagne dans l’historique.",
          html`<a class="button primary" href="#/prepare">Préparer le projet</a>`);
      }
    } else if(page==="results") {
      let chosen=kind||campaignId();
      if(!chosen&&state.context?.kind==="mission") {
        const mission=await api("/missions/"+state.context.id); chosen=mission.campaign_id;
      }
      if(chosen) {
        const record=await api("/campaigns/"+chosen); if(token!==navigation) return;
        state.campaign=record; remember("forest.campaign",chosen);
        if(record.mission_id) {
          state.mission=await api("/missions/"+record.mission_id); context("mission",record.mission_id);
        } else context("campaign",chosen);
        name=state.campaign.name; view=resultsView(state.campaign);
      } else view=empty("Aucun résultat pour ce projet","Aucune campagne n’a été confirmée pour le projet sélectionné. Les campagnes existantes restent dans l’historique.",
        html`<a class="button secondary" href="#/history">Voir l’historique</a>`);
    } else if(page==="history") {
      state.history=await api("/history"); view=historyMarkup();
    } else {
      state.connection=await api("/connection");
      view=settingsView(state.info,state.campaigns.length,state.connection,state.connectionTest);
    }
    if(token!==navigation) return;
    render(app,shell(page,name)); render(main(),view);
    syncTheme();
    const draft=page==="prepare"&&state.drafts.get(state.project?.id);
    if(draft) {
      const form=document.querySelector("#contract-form");
      effortOptions(draft.model,draft.reasoning_effort);
      for(const [key,value] of Object.entries(draft)) {
        const field=key==="libraries"?null:form.elements.namedItem(key);
        if(field&&field.type!=="checkbox") field.value=value;
      }
      for(const [key,value] of Object.entries(draft.__checks||{})) {
        const field=key.startsWith("libraries:")?form.querySelector('input[name="libraries"][value="'+key.slice(10)+'"]'):form.elements.namedItem(key);
        if(field) field.checked=value;
      }
      state.dirty=true;
      document.querySelector("#save-state").textContent="Brouillon restauré · à enregistrer";
      document.querySelector('[data-action="prepare"]').disabled=true;
    }
    syncFormControls(document.querySelector("#contract-form"));
    if(page==="project"&&!state.project) document.querySelector("#project-name").value=state.uploadName;
    document.title=(name?name+" · ":"")+"Forest — Espace de travail";
    landFocus();
  } catch(error) {
    if(token!==navigation) return;
    render(main(),empty("Cet écran n’est pas disponible",error.message,
      html`<button class="button primary" data-action="retry">Réessayer</button>`));
    landFocus();
  }
}

function displayLiveMission(mission,campaign) {
  const target=main(), board=target.querySelector(".forest-scroll");
  const pagePosition=[window.scrollX,window.scrollY], boardPosition=[board?.scrollLeft||0,board?.scrollTop||0];
  const focus=focusKey(target);
  const opened=[...target.querySelectorAll("details[open]")].map(el=>el.querySelector("summary")?.textContent);
  const view=remoteView(mission,campaign);
  state.mission=mission; state.campaign=campaign;
  // Keep the shell in place: no loading screen or scroll reset between observations.
  render(target,view);
  const canvas=target.querySelector(".forest-canvas"), zoom=target.querySelector("#zoom-value");
  if(canvas) canvas.style.zoom=state.zoom;
  if(zoom) zoom.textContent=Math.round(state.zoom*100)+" %";
  const nextBoard=target.querySelector(".forest-scroll");
  if(nextBoard) { nextBoard.scrollLeft=boardPosition[0]; nextBoard.scrollTop=boardPosition[1]; }
  target.querySelectorAll("details").forEach(el=>{
    if(opened.includes(el.querySelector("summary")?.textContent)) el.open=true;
  });
  restoreFocus(focus,target);
  window.scrollTo(...pagePosition);
}

const pollMission=createMissionPoller({
  current:()=>{
    if(document.hidden) return null;
    const route=location.hash, following=route.startsWith("#/mission/run/") ||
      (route==="#/mission"&&state.context?.kind==="mission");
    if(!following||state.busy||state.trial||!state.mission||state.mission.state==="completed"||
      document.querySelector("#events-panel:not([hidden])")) return null;
    const requested=route.startsWith("#/mission/run/")?route.split("/")[3]:state.context.id;
    if(requested!==state.mission.id) return null;
    return {id:requested,navigation,selection,route};
  },
  load:api,
  display:displayLiveMission,
  failed:error=>notify("Actualisation retardée. Les dernières données restent visibles. "+error.message,true),
});

async function operation(callback) {
  if(state.busy) return;
  state.busy=true; app.setAttribute("aria-busy","true"); document.body.classList.add("working");
  try { await callback(); }
  catch(error) { notify(error.message,true); }
  finally { state.busy=false; app.removeAttribute("aria-busy"); document.body.classList.remove("working"); }
}

function acceptFiles(files) {
  const ignored=new Set([".git",".venv","node_modules","__pycache__",".pytest_cache",".ruff_cache"]);
  const chosen=files.filter(file=>!(file.relativePath||file.webkitRelativePath||file.name)
    .replaceAll("\\","/").split("/").some(p=>ignored.has(p.toLowerCase())));
  if(!chosen.length) throw new Error("Aucun fichier de projet à importer.");
  if(chosen.length>state.info.limits.file_count) throw new Error("Le projet dépasse 2 000 fichiers.");
  if(chosen.reduce((n,f)=>n+f.size,0)>state.info.limits.upload_bytes) throw new Error("Le dépôt dépasse 64 Mio.");
  state.uploadName=document.querySelector("#project-name")?.value||state.uploadName;
  state.uploads=chosen;
  const focus=focusKey(main());
  restoreFocus(focus,render(main(),projectView(null,chosen,state.projects,state.info)));
  document.querySelector("#project-name").value=state.uploadName;
}

async function droppedFiles(transfer) {
  const roots=[...transfer.items].filter(i=>i.kind==="file").map(i=>i.webkitGetAsEntry?.());
  if(!roots.length || roots.some(r=>!r)) return [...transfer.files];
  const files=[];
  async function visit(entry,prefix="",depth=0) {
    if(depth>20||files.length>2000) throw new Error("Ce dossier dépasse les limites d’import.");
    if([".git",".venv","node_modules","__pycache__"].includes(entry.name.toLowerCase())) return;
    if(entry.isFile) {
      const file=await new Promise((resolve,reject)=>entry.file(resolve,reject));
      file.relativePath=prefix+file.name; files.push(file);
    } else {
      const reader=entry.createReader();
      while(true) {
        const entries=await new Promise((resolve,reject)=>reader.readEntries(resolve,reject));
        if(!entries.length) break;
        for(const child of entries) await visit(child,prefix+entry.name+"/",depth+1);
      }
    }
  }
  for(const root of roots) await visit(root);
  return files;
}

function formContract() {
  const form=document.querySelector("#contract-form");
  if(!form.reportValidity()) return null;
  const data=validationFormValues(searchFormValues(Object.fromEntries(new FormData(form))));
  delete data.output_ignore_times; // Mirrored in output_ignore_pattern.
  data.duration_minutes=Number(data.duration_minutes);
  data.run_timeout_seconds=Number(data.run_timeout_seconds);
  data.build_timeout_seconds=Number(data.build_timeout_seconds);
  data.editable_paths=data.editable_paths.split(/\r?\n/).map(s=>s.trim()).filter(Boolean);
  data.output_files=(data.output_files||"").split(/\r?\n/).map(s=>s.trim()).filter(Boolean);
  data.libraries=[...form.querySelectorAll('input[name="libraries"]:checked')].map(input=>input.value);
  data.python_packages=(data.python_packages||"").split(/\r?\n/).map(s=>s.trim()).filter(Boolean);
  return data;
}
async function saveContract() {
  const value=formContract(); if(!value) return false;
  selectProject(await api("/projects/"+state.project.id+"/contract",{method:"PUT",body:JSON.stringify(value)}));
  state.drafts.delete(state.project.id); state.dirty=false; return true;
}

// The assistant's answers; blank paths are proposed by the server from the login.
const connectionAnswers = form => Object.fromEntries([...new FormData(form)].map(([k,v])=>[k,String(v).trim()]));
async function saveConnection() {
  const form=document.querySelector("#connection-form");
  if(!form.reportValidity()) return false;
  state.connection=await api("/connection",{method:"PUT",body:JSON.stringify(connectionAnswers(form))});
  state.info=await api("/info");
  return true;
}
function showSettings() {
  const scope=main(), focus=focusKey(scope);
  restoreFocus(focus,render(scope,settingsView(state.info,state.campaigns.length,state.connection,state.connectionTest)));
}

async function selectTrial(id) {
  const token=++selection, route=navigation;
  state.source=null;
  const trial=await api("/campaigns/"+state.campaign.id+"/trials/"+encodeURIComponent(id));
  if(token!==selection||route!==navigation) return;
  state.trial=trial;
  document.querySelectorAll(".node").forEach(n=>{
    const selected=n.dataset.node===id;
    n.classList.toggle("selected",selected);
    if(selected) n.setAttribute("aria-current","true"); else n.removeAttribute("aria-current");
  });
  const status=document.querySelector("#trial-status");
  if(status) status.textContent="Variante "+short(trial.id)+" affichée.";
  await showTrialTab(state.tab);
}
async function showTrialTab(tab,path) {
  if(!state.trial) return;
  const token=++selection, route=navigation, trial=state.trial;
  state.tab=tab;
  const panel=document.querySelector("#trial-panel"); if(!panel) return;
  // A tab or the file picker keeps the focus across the re-render.
  restoreFocus(focusKey(panel),render(panel,trialPane(trial,state.source,tab)));
  if(["code","diff"].includes(tab)&&trial.files.length) {
    const name=path||state.source?.path||trial.files[0];
    const result=await api("/campaigns/"+state.campaign.id+"/trials/"+trial.id+"/source?path="+encodeURIComponent(name));
    if(token!==selection||route!==navigation) return;
    state.source=result;
    restoreFocus(focusKey(panel),render(panel,trialPane(trial,result,tab)));
  }
}

app.addEventListener("click",event=>{
  const node=event.target.closest("[data-node]");
  if(node) { operation(()=>selectTrial(node.dataset.node)); return; }
  const tab=event.target.closest("[data-tab]");
  if(tab) { operation(()=>showTrialTab(tab.dataset.tab)); return; }
  const action=event.target.closest("[data-action]");
  if(!action||action.disabled) return;
  event.preventDefault();
  const name=action.dataset.action;
  if(name==="toggle-theme") {
    const theme=document.documentElement.dataset.theme==="light"?"dark":"light";
    document.documentElement.dataset.theme=theme; remember("forest.theme",theme); syncTheme(); return;
  }
  if(name==="history-page") {
    state.historyPage=Number(action.dataset.page);
    render(main(),historyMarkup());
    document.querySelector('.history-pagination [aria-current="page"]')?.focus({preventScroll:true});
    return;
  }
  if(name==="choose-files"||name==="choose-folder") {
    document.querySelector(name==="choose-files"?"#files-input":"#folder-input").click(); return;
  }
  if(name==="new-project") { state.uploads=[]; state.uploadName=""; go("#/project/new"); return; }
  if(name==="attach") { state.attachmentRole=action.dataset.role; document.querySelector("#attachment-input").click(); return; }
  if(name.startsWith("zoom-")) {
    state.zoom=name==="zoom-fit"?1:Math.max(.5,Math.min(2,state.zoom+(name==="zoom-in"?.15:-.15)));
    document.querySelector(".forest-canvas").style.zoom=state.zoom;
    document.querySelector("#zoom-value").textContent=Math.round(state.zoom*100)+" %"; return;
  }
  if(name==="show-events"||name==="show-analyses") {
    const panel=document.querySelector("#events-panel"); panel.hidden=false; eventsOpener=name;
    render(panel,eventsView(state.campaign,name==="show-analyses"));
    panel.scrollIntoView({behavior:reducedMotion()?"auto":"smooth",block:"start"});
    panel.querySelector('[data-action="hide-events"]').focus({preventScroll:true}); return;
  }
  if(name==="hide-events") {
    document.querySelector("#events-panel").hidden=true;
    document.querySelector('[data-action="'+eventsOpener+'"]')?.focus(); return;
  }
  operation(async()=>{
    if(name==="retry") await showRoute();
    else if(name==="test-connection") {
      if(!await saveConnection()) return;
      state.connectionTest=await api("/connection/test",{method:"POST"});
      showSettings();
      notify(state.connectionTest.ok?"Connexion à ROMEO vérifiée.":"Connexion à ROMEO : des points sont à corriger.",!state.connectionTest.ok);
    } else if(name==="apply-connection-suggestions") {
      const form=document.querySelector("#connection-form");
      for(const [key,value] of Object.entries(state.connectionTest?.suggestions||{})) form.elements.namedItem(key).value=value;
      notify("Valeurs reprises. Enregistrez, puis testez à nouveau.");
    } else if(name==="import") {
      const form=new FormData();
      for(const file of state.uploads) form.append("files",file,file.name);
      form.append("paths",JSON.stringify(state.uploads.map(f=>f.relativePath||f.webkitRelativePath||f.name)));
      form.append("name",document.querySelector("#project-name").value.trim()||state.uploads[0]?.name||"Projet");
      selectProject(await api("/projects",{method:"POST",body:form})); state.uploads=[];
      notify("Projet importé. Complétez son contrat de vérification."); go("#/prepare/"+state.project.id);
    } else if(name==="migrate-project") {
      selectProject(await api("/projects/"+state.project.id+"/migrate",{method:"POST"}));
      notify("Nouvelle copie créée ; l’original est conservé."); go("#/prepare/"+state.project.id);
    } else if(name==="resume-tracking") {
      state.mission=await api("/missions/"+state.mission.id+"/resume-tracking",{method:"POST"});
      notify("Réconciliation du job existant demandée."); await showRoute();
    } else if(name==="stop") {
      state.mission=await api("/missions/"+state.mission.id+"/stop",{method:"POST"});
      notify("Demande d’arrêt sauvegardée."); await showRoute();
    } else if(name==="launch") {
      const mission=await api("/prepared/"+state.prepared.id+"/launch",{method:"POST"});
      state.mission=mission; context("mission",mission.id);
      notify("Mission prise en charge. Le suivi est sauvegardé."); go("#/mission/run/"+mission.id);
    } else if(name==="prepare") {
      if(!await saveContract()) return;
      const mission=await api("/projects/"+state.project.id+"/prepare",{method:"POST"});
      state.prepared=mission; context("prepared",mission.id); notify("Le dossier de mission est sauvegardé."); go("#/mission/prepared/"+mission.id);
    }
  });
});

app.addEventListener("submit",event=>{
  if(event.target.id==="connection-form") {
    event.preventDefault(); operation(async()=>{
      if(await saveConnection()) { state.connectionTest=null; showSettings(); notify("Connexion enregistrée. Testez-la avant de lancer une mission."); }
    });
    return;
  }
  if(event.target.id!=="contract-form") return;
  event.preventDefault(); operation(async()=>{
    if(await saveContract()) {
      const scope=main(), focus=focusKey(scope), lost=document.activeElement!==scope&&scope.contains(document.activeElement);
      render(scope,prepareView(state.project,state.info)); syncFormControls(document.querySelector("#contract-form"));
      if(!restoreFocus(focus,scope)&&lost) scope.querySelector('#contract-form [type="submit"]')?.focus({preventScroll:true});
      notify("Contrat sauvegardé.");
    }
  });
});
// A field to correct inside the folded advanced settings must be visible to be reported:
// "invalid" does not bubble, and it fires before the browser focuses the field.
app.addEventListener("invalid",event=>{
  for(let folded=event.target.closest?.("details");folded;folded=folded.parentElement?.closest("details"))
    folded.open=true;
},true);
app.addEventListener("input",event=>{
  if(event.target.id==="model-choice") {
    effortOptions(event.target.value,document.querySelector("#effort-choice").value);
  }
  if(event.target.closest("#contract-form")) {
    const form=document.querySelector("#contract-form");
    syncCores(form,event.target);
    if(event.target.name==="output_ignore_times")
      form.elements.namedItem("output_ignore_pattern").value=event.target.checked?event.target.dataset.pattern:"";
    if(event.target.name==="output_ignore_pattern")
      form.elements.namedItem("output_ignore_times").checked=Boolean(event.target.value.trim());
    syncFormControls(form);
    state.dirty=true;
    state.drafts.set(state.project.id,{...Object.fromEntries(new FormData(form)),
      // The library boxes share one name: each is kept under its own value.
      __checks:Object.fromEntries([...form.querySelectorAll('input[type="checkbox"]')].map(el=>[el.name==="libraries"?"libraries:"+el.value:el.name,el.checked]))});
    document.querySelector("#save-state").textContent="Modifications à enregistrer";
    // Saving validates readiness; preparing remains disabled until that validation.
    document.querySelector('[data-action="prepare"]').disabled=true;
  }
  // Paths derived from the login follow it, unless they were changed by hand.
  if(event.target.name==="login"&&event.target.closest("#connection-form")) {
    const form=event.target.form, before=form.dataset.login??event.target.defaultValue, after=event.target.value.trim();
    for(const el of form.querySelectorAll("[data-template]")) {
      if(!el.value||el.value===el.dataset.template.replaceAll("{login}",before))
        el.value=after?el.dataset.template.replaceAll("{login}",after):"";
    }
    form.dataset.login=after;
  }
  if(event.target.id==="project-name") state.uploadName=event.target.value;
  if(event.target.id==="history-search") {
    state.query=event.target.value; state.historyPage=1;
    const start=event.target.selectionStart;
    render(main(),historyMarkup());
    const search=document.querySelector("#history-search"); search.focus(); search.setSelectionRange(start,start);
  }
});
app.addEventListener("change",event=>operation(async()=>{
  const el=event.target;
  if(["files-input","folder-input"].includes(el.id)) {
    if(el.files.length) acceptFiles([...el.files]);
  } else if(el.id==="project-picker") go(el.value?"#/project/"+el.value:"#/project/new");
  else if(el.id==="source-file") await showTrialTab(state.tab,el.value);
  else if(el.id==="history-filter"||el.id==="history-page-size") {
    if(el.id==="history-filter") state.filter=el.value;
    else state.historyPageSize=Number(el.value);
    state.historyPage=1; render(main(),historyMarkup());
    document.getElementById(el.id)?.focus({preventScroll:true});
  }
  else if(el.id==="attachment-input"&&el.files.length) {
    const form=new FormData(); form.append("file",el.files[0]); form.append("role",state.attachmentRole);
    selectProject(await api("/projects/"+state.project.id+"/attachments",{method:"POST",body:form}));
    const focus=focusKey(main());
    restoreFocus(focus,render(main(),projectView(state.project,[],state.projects,state.info))); notify("Document ajouté au projet.");
  }
}));
app.addEventListener("keydown",event=>{
  if(!["Enter"," "].includes(event.key)) return;
  if(event.target.matches("[data-node]")) { event.preventDefault(); operation(()=>selectTrial(event.target.dataset.node)); }
});
app.addEventListener("dragover",event=>{
  const zone=event.target.closest("#dropzone");
  if(zone) { event.preventDefault(); zone.classList.add("dragging"); }
});
app.addEventListener("dragleave",event=>event.target.closest("#dropzone")?.classList.remove("dragging"));
app.addEventListener("drop",event=>{
  if(!event.target.closest("#dropzone")) return;
  event.preventDefault();
  // Capture entries while the browser's DataTransfer is still readable.
  const files=droppedFiles(event.dataTransfer);
  operation(async()=>acceptFiles(await files));
});
window.addEventListener("hashchange",showRoute);
window.addEventListener("storage",event=>{
  if(event.key!==null&&event.key!=="forest.theme") return;
  document.documentElement.dataset.theme=event.newValue==="light"?"light":"dark";
  syncTheme();
});
document.querySelector(".skip-link").addEventListener("click",event=>{ event.preventDefault(); main()?.focus(); });
window.addEventListener("beforeunload",event=>{ if(state.drafts.size) { event.preventDefault(); event.returnValue=""; } });
showRoute();
document.addEventListener("visibilitychange",()=>{
  document.documentElement.classList.toggle("page-hidden",document.hidden);
  if(!document.hidden) pollMission();
});
setInterval(pollMission,10000);
