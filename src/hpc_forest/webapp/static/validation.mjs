import {html, safeJSON} from "./helpers.mjs";

// extra is an html`` attribute fragment.
const number=(name,label,value,extra="")=>
  html`<label class="field">${label}<input type="number" name="validation_${name}" value="${value??""}" ${extra}></label>`;
const select=(name,label,value,choices)=>html`<label class="field">${label}<select name="validation_${name}">${
  choices.map(([key,text])=>html`<option value="${key}" ${key===value?"selected":""}>${text}</option>`)}</select></label>`;

// validationControls and validationSummary return primitive strings because tests read them with
// assert.match; views.mjs nests them with trusted().
export function validationControls(contract) {
  const c=contract.execution_validation||{};
  const fields=[
    number("nodes","Nœuds",c.nodes??1,html`min="1" max="1" required`),
    number("sockets_per_node","Processeurs physiques par nœud",c.sockets_per_node,html`min="1" max="64" placeholder="Non imposé"`),
    number("cpus_per_task","CPU réservés",c.cpus_per_task??2,html`min="1" max="4096" required`),
    number("mem_gb","Mémoire par nœud (Gio)",c.mem_gb,html`min="1" max="1536" placeholder="8 par défaut dans l’application"`),
    select("cpu_architecture","Architecture CPU",c.cpu_architecture||"",[["","Non imposée"],["x86_64","x86-64"],["aarch64","ARM64"]]),
    select("cpu_vendor","Fabricant CPU",c.cpu_vendor||"",[["","Non imposé"],["AuthenticAMD","AMD"],["GenuineIntel","Intel"]]),
    html`<label class="field">Version GCC et G++<input name="validation_gcc_version" value="${c.gcc_version||""}" placeholder="Non imposée, par exemple 14.2.0"></label>`,
    number("threads_per_core","Threads matériels maximum par cœur",c.threads_per_core??1,html`min="1" max="8" required`),
    select("parallelism","Parallélisme du programme",c.parallelism||"not_required",
      [["not_required","Ressources seules · nombre de threads non imposé"],
       ["gnu_openmp_required","Exiger du calcul parallèle · OpenMP GNU"]]),
    number("required_threads","Threads de calcul attendus",c.required_threads??c.cpus_per_task??2,html`min="1" max="4096" required`),
    select("omp_proc_bind","Placement",c.omp_proc_bind||"close",[["close","Proches (close)"],["spread","Répartis (spread)"]]),
    select("omp_places","Placement sur",c.omp_places||"cores",[["cores","Cœurs physiques"],["threads","Threads matériels"]]),
    select("omp_wait_policy","Attente OpenMP",c.omp_wait_policy||"active",[["active","Active"],["passive","Passive"]]),
  ];
  const criteria=[
    number("min_work_cpu_ns","Travail CPU minimum par thread (ns)",c.min_work_cpu_ns??5000,html`min="1000" max="1000000000" required`),
    number("min_parallel_cpu_ratio","Rapport minimum CPU de calcul / durée",c.min_parallel_cpu_ratio??1.01,html`min="1.001" max="4096" step="any" required`),
  ];
  const enabled=select("enabled","Contrôler la configuration",contract.execution_validation?"yes":"no",
    [["no","Profil existant · parallélisme non vérifié"],["yes","Définir un contrat de validation"]]);
  return String(html`<section class="card execution-validation"><h2>Configuration et validation</h2>${enabled}<fieldset data-validation-fields ${contract.execution_validation?"":"disabled"}><p class="small muted">Ces exigences sont figées pour chaque nouvelle campagne. Le contrôle actuel prend en charge une allocation CPU sur un nœud.</p>${fields}<details><summary>Critères du contrôle de calcul</summary>${criteria}<p class="small muted">Le contrôle observe les équipes OpenMP GNU, le temps CPU hors synchronisations interceptées et leur placement. Une exécution instrumentée distincte sert de preuve ; elle ne participe pas au score. Du travail artificiel reste à exclure par revue du code.</p></details></fieldset></section>`);
}

export function syncValidationControls(form) {
  if(!form) return;
  const enabled=form.querySelector('[name="validation_enabled"]');
  const fields=form.querySelector('[data-validation-fields]');
  if(fields&&enabled) fields.disabled=enabled.value!=="yes";
}

export function validationFormValues(values) {
  const result={...values}, config={};
  delete result.compute_cores; // Mirrored in the validation fields by syncCores.
  const numbers=new Set(["nodes","sockets_per_node","cpus_per_task","threads_per_core",
    "required_threads","min_work_cpu_ns","min_parallel_cpu_ratio","mem_gb"]);
  const optional=new Set(["mem_gb","cpu_vendor","cpu_architecture","gcc_version"]);
  for(const [key,value] of Object.entries(values)) {
    if(!key.startsWith("validation_")) continue;
    delete result[key];
    const field=key.slice(11);
    if(optional.has(field)&&value==="") continue;
    if(field!=="enabled") config[field]=numbers.has(field)?(value===""?null:Number(value)):value;
  }
  result.execution_validation=values.validation_enabled==="yes"?config:null;
  return result;
}

export function validationSummary(value={},title="Configuration et validation") {
  const required=value?.required, allocation=value?.allocation;
  const proof=value?.winner||value?.evidence, parallel=proof?.parallelism;
  const region=parallel?.regions?.find(r=>r.passed)||parallel?.regions?.slice(-1)[0];
  const resourceText=required ? required.nodes+' nœud · '+(required.sockets_per_node??"nombre non imposé de")+
    ' processeur(s) · '+required.cpus_per_task+' CPU réservés'+
    (required.mem_gb?' · '+required.mem_gb+' Gio':'')+
    (required.cpu_vendor?' · '+required.cpu_vendor:'')+
    (required.cpu_architecture?' · '+required.cpu_architecture:'')+
    (required.gcc_version?' · GCC '+required.gcc_version:'') : 'Contrat de ressources non enregistré';
  const states={passed:"Parallélisme observé",failed:"Validation refusée",reference_only:"Original de référence · parallélisme non validé",
    not_required:"Parallélisme non exigé"};
  const status=parallel?.status ? states[parallel.status]||"Preuve non reconnue" :
    required?.parallelism==="gnu_openmp_required"?"Parallélisme requis · preuve en attente":"Parallélisme non vérifié";
  const threads=required?html`<div><dt>Threads de calcul</dt><dd>${required.parallelism==="gnu_openmp_required"?
    required.required_threads+" requis":"Non imposés"}</dd></div><div><dt>Placement</dt><dd>${required.omp_proc_bind+" / "+required.omp_places+" / "+required.omp_wait_policy}</dd></div>`:"";
  const observed=allocation?.status==="passed"?
    allocation.allowed_cpus.length+" CPU · "+allocation.physical_cores+" cœurs · "+allocation.sockets.length+" processeur(s) observés":
    allocation?.status==="failed"?"Non conforme":"Non vérifiée";
  const cpu=allocation?.cpu?html`<div><dt>CPU observé</dt><dd>${allocation.cpu.model}</dd></div>`:"";
  const participation=region?html`<div><dt>Participation</dt><dd>${region.active_threads+" threads avec travail CPU · "+region.distinct_cpus+" CPU distincts"}</dd></div>`:"";
  const limitations=parallel?.limitations?html`<p class="small muted">La mesure du travail CPU ne prouve pas à elle seule sa contribution au résultat ; une revue du code reste nécessaire.</p>`:"";
  return String(html`<section class="card execution-validation"><h2>${title}</h2><dl class="key-values"><div><dt>Demandé</dt><dd>${resourceText}</dd></div>${threads}<div><dt>Allocation</dt><dd>${observed}</dd></div><div><dt>Calcul</dt><dd>${status}</dd></div>${cpu}${participation}</dl><p class="small muted">CPU réservés et threads de calcul sont vérifiés séparément. La justesse reste soumise aux tests protégés.</p>${limitations}<details><summary>Contrat et preuves enregistrées</summary><pre>${safeJSON(value||{})}</pre></details></section>`);
}

// The simple core choice of the main form. One core keeps the historical sequential profile
// (no validation contract). N cores reserve N+1 CPUs, one for the model client, and give the
// program N OpenMP threads without requiring parallel work: a sequential version stays valid.
export const CORE_CHOICES=[1,4,8,16,32,64,96];
export function corePreset(cores) {
  return cores>1?{nodes:1,cpus_per_task:cores+1,required_threads:cores,parallelism:"not_required"}:null;
}
const PRESET_DEFAULTS={nodes:1,sockets_per_node:null,threads_per_core:1,parallelism:"not_required",
  min_work_cpu_ns:5000,min_parallel_cpu_ratio:1.01,omp_proc_bind:"close",omp_places:"cores",omp_wait_policy:"active"};
// The core count a contract stands for, or "custom" when the advanced settings changed it.
export function presetCores(contract) {
  const v=contract.execution_validation;
  if(!v) return 1;
  const extra=["mem_gb","cpu_vendor","cpu_architecture","gcc_version"].some(key=>v[key]!==undefined&&v[key]!==null);
  const plain=Object.entries(PRESET_DEFAULTS).every(([key,value])=>v[key]===undefined||v[key]===value);
  return !extra&&plain&&CORE_CHOICES.includes(v.required_threads)&&v.cpus_per_task===v.required_threads+1?
    v.required_threads:"custom";
}
export function coresControl(contract) {
  const chosen=contract.target==="gpu"?1:presetCores(contract);
  const options=CORE_CHOICES.map(n=>html`<option value="${n}" ${chosen===n?"selected":""}>${n===1?"1 cœur · programme séquentiel":n+" cœurs"}</option>`);
  return html`<label class="field">Cœurs pour votre programme<select name="compute_cores" ${contract.target==="gpu"?"disabled":""}>${options}<option value="custom" ${chosen==="custom"?"selected":""}>Réglage avancé</option></select><small>Cœurs ROMEO donnés au programme pendant les mesures. Au-delà de 1, les modèles peuvent paralléliser le calcul avec OpenMP ; une version séquentielle reste acceptée. La version d’origine est mesurée dans les mêmes conditions.</small></label>`;
}
// Keep the core choice and the advanced validation fields in agreement, whichever was edited.
export function syncCores(form,target) {
  const cores=form?.querySelector('[name="compute_cores"]');
  if(!cores||!target?.name) return;
  const set=(name,value)=>{ const field=form.querySelector(`[name="validation_${name}"]`); if(field) field.value=value; };
  if(target.name==="target") {
    cores.disabled=target.value==="gpu";
    if(target.value==="gpu") { cores.value="1"; set("enabled","no"); }
  } else if(target.name==="compute_cores"&&target.value!=="custom") {
    const preset=corePreset(Number(target.value));
    set("enabled",preset?"yes":"no");
    if(preset) {
      const values={...PRESET_DEFAULTS,...preset,sockets_per_node:"",mem_gb:"",cpu_architecture:"",cpu_vendor:"",gcc_version:""};
      for(const [key,value] of Object.entries(values)) set(key,value);
    }
  } else if(target.name.startsWith("validation_")) cores.value="custom";
  syncValidationControls(form);
}
