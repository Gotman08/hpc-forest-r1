import {html, seconds} from "./helpers.mjs";

export const searchChoices = [
  ["ab-mcts-a/gaussian","AB-MCTS-A · gaussien (défaut)"],
  ["ab-mcts-a/beta","AB-MCTS-A · bêta"],
  ["ab-mcts-m","AB-MCTS-M · expérimental"],
  ["standard-mcts","MCTS classique · témoin"],
  ["repeated-sampling","Essais indépendants · témoin"],
  ["sequential-refinement","Raffinement séquentiel · témoin"]
];

// Final assembly after the research; the first is the application default.
export const integrationChoices = [
  ["memory-guided-v1","Guidé par la mémoire (défaut)"],
  ["best-graft-v1","Greffes remesurées sur le meilleur programme"]
];

export function searchControls(contract,info) {
  const policy=contract.search||{algorithm:"ab-mcts-a",distribution:"gaussian"};
  const selected=policy.algorithm+(policy.algorithm==="ab-mcts-a"?"/"+policy.distribution:"");
  const pool=contract.generator_pool||[], models=info.models||[{id:"gpt-6-luna",label:"GPT-6 Luna",efforts:["max"]}];
  const canM=info.connection?.search_algorithms?.[contract.target]?.includes("ab-mcts-m");
  const choices=searchChoices.map(([id,label])=>{
    const locked=id==="ab-mcts-m"&&!canM;
    return html`<option value="${id}" ${id===selected?"selected ":""}${locked?"disabled":""}>${label}${locked?" · profil requis":""}</option>`;
  });
  const generators=models.map(m=>{
    const choice=pool.find(p=>p.model===m.id), primary=contract.model===m.id;
    const effort=choice?.reasoning_effort||(primary?contract.reasoning_effort:"")||"max";
    const efforts=m.efforts.map(v=>html`<option ${v===effort?"selected":""}>${v}</option>`);
    return html`<div class="generator-option"><label><input type="checkbox" name="generator_${m.id}" data-generator="${m.id}" ${choice||(primary&&!pool.length)?"checked":""}> ${m.label}${primary?" · modèle principal":""}</label><select name="generator_effort_${m.id}" aria-label="Effort ${m.label}">${efforts}</select></div>`;
  });
  const integration=integrationChoices.some(([id])=>id===contract.forest_integration)?contract.forest_integration:integrationChoices[0][0];
  const assembly=integrationChoices.map(([id,label])=>html`<option value="${id}" ${id===integration?"selected":""}>${label}</option>`);
  // Measurement settings of the campaign: they change what a search reward means.
  const seed=contract.seed??23, pairs=contract.search_remeasure??3;
  const measurement=html`<label class="field">Remesure d’un gain annoncé<input type="number" name="search_remeasure" value="${pairs}" min="0" max="20" required><small>Paires neuves, entrelacées avec la référence, pour un essai qui annonce au moins 3 % de gain. Sa récompense vient de cette remesure. 0 la désactive.</small></label><label class="field">Graine<input type="number" name="seed" value="${seed}" min="0" max="1000000000" required><small>Fixe les tirages de la recherche. Une autre graine répète la campagne de façon indépendante.</small></label>`;
  return html`<section class="card"><h2>Stratégie de recherche</h2><label class="field">Exploration<select name="search_policy">${choices}</select><small>TreeQuest de Sakana AI. Le défaut conserve la recherche actuelle.</small></label><label class="pool-toggle"><input type="checkbox" name="mix_generators" ${pool.length?"checked":""}> Modèles des arbres distincts de Mother</label><p class="muted small">Désactivé : le modèle principal fait tout. Activé : Mother, sa critique, les analystes et l’assemblage final gardent le modèle principal ; les arbres de recherche utilisent les modèles cochés. Avec plusieurs modèles cochés, la recherche choisit entre eux.</p><div id="generator-options" ${pool.length?"":"hidden"}>${generators}<small>Décochez le modèle principal pour réserver ce modèle à Mother. Le choix doit différer du modèle principal seul.</small></div><label class="pool-toggle"><input type="checkbox" name="diversity_archive" ${contract.evolution?.enabled?"checked":""}> Conserver des variantes différentes</label><p class="muted small">Garder des codes corrects variés, même moins rapides, comme pistes pour les analyses et combinaisons.</p><label class="pool-toggle"><input type="checkbox" name="web_research" ${contract.web_research===false?"":"checked"}> Recherche web pendant la mission</label><p class="muted small">Mother et les générateurs cherchent des techniques, articles et réponses d’experts sur le web. Les requêtes quittent ROMEO, sans code ni données du projet.</p><label class="field">Assemblage final<select name="forest_integration">${assembly}</select><small>Greffes : Mother améliore le meilleur programme avec une idée d’un autre arbre par étape. Une greffe n’est gardée que si une remesure entrelacée contre la base borne son gain au-dessus du gain minimal.</small></label>${measurement}</section>`;
}

export function searchFormValues(data) {
  const [algorithm,distribution]=(data.search_policy||"ab-mcts-a/gaussian").split("/");
  const search={algorithm,...(algorithm==="ab-mcts-a"?{distribution}:{} )};
  const generator_pool=[];
  if(data.mix_generators) {
    // The control model joins the trees only when its box is checked.
    const checked=Object.keys(data).filter(key=>key.startsWith("generator_")&&!key.startsWith("generator_effort_")&&data[key])
      .map(key=>key.slice("generator_".length));
    for(const model of [...checked.filter(m=>m===data.model),...checked.filter(m=>m!==data.model)])
      generator_pool.push({model,reasoning_effort:data["generator_effort_"+model]||(model===data.model?data.reasoning_effort:"max")});
    if(!generator_pool.length) throw new Error("Choisissez au moins un modèle pour les arbres.");
    if(generator_pool.length===1&&generator_pool[0].model===data.model&&generator_pool[0].reasoning_effort===data.reasoning_effort)
      throw new Error("Choisissez un autre modèle ou un autre effort que le modèle principal seul.");
  }
  const clean=Object.fromEntries(Object.entries(data).filter(([key])=>
    key!=="search_policy"&&key!=="mix_generators"&&!key.startsWith("generator_")&&key!=="__checks"&&key!=="diversity_archive"&&key!=="web_research"));
  const numbers=Object.fromEntries(["seed","search_remeasure"].filter(key=>key in clean).map(key=>[key,Number(clean[key])]));
  return {...clean,...numbers,search,generator_pool,evolution:{enabled:!!data.diversity_archive},web_research:!!data.web_research};
}

export function syncGeneratorControls(form) {
  if(!form) return;
  const enabled=form.elements.namedItem("mix_generators")?.checked;
  const options=form.querySelector("#generator-options");
  if(!options) return;
  options.hidden=!enabled;
  for(const item of options.querySelectorAll("input,select")) item.disabled=!enabled;
}

export function searchSummary(campaign) {
  const d=campaign.search_diagnostics;
  if(!d) return html``;
  const trees=d.trees||[], total=key=>trees.reduce((n,t)=>n+(t[key]||0),0);
  const used=d.models.map(m=>html`<p class="small"><strong>${m.model}${m.effort?" · "+m.effort:""}</strong><br>${m.admitted} essais · ${m.correct} corrects · ${m.unscored} sans score<br>Meilleur essai : ${seconds(m.best_seconds)}</p>`);
  const a=campaign.advisor;
  const advisor=a?.enabled?html`<p class="small"><strong>Conseiller TabPFN — historique archivé</strong><br>${Number(a.calls||0)} appels · ${Number(a.reorders||0)}${a.scope==="treequest_parent_proposals"?" choix de parent modifiés · ":" priorités modifiées · "}${seconds(a.seconds||0)}<br>État : ${a.last_status||"Aucun avis émis"}</p>`:"";
  return html`<section class="card"><h2>Exploration mesurée</h2><p><strong>${d.policy}</strong></p><dl class="key-values small"><div><dt>Essais depuis la racine</dt><dd>${total("root_trials")}</dd></div><div><dt>Essais depuis un parent</dt><dd>${total("refinements")}</dd></div><div><dt>Profondeur maximale</dt><dd>${Math.max(0,...trees.map(t=>t.max_depth))}</dd></div></dl><details><summary>Générateurs utilisés</summary>${used}</details><p class="muted tiny">Essais admis, y compris les échecs. Les générateurs n’ont pas reçu les mêmes programmes : ce tableau ne les classe pas.</p>${advisor}</section>`;
}
