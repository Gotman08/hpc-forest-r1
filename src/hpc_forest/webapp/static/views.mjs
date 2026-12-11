import {html, trusted, seconds, speedup, size, date, badge, short, routeFor, safeJSON} from "./helpers.mjs";
import {icon} from "./icons.mjs";
import {forestMarkup} from "./graph.mjs";
import {searchControls, searchSummary} from "./search.mjs";
import {historyPage, HISTORY_PAGE_SIZES} from "./history.mjs";
import {resultCharts} from "./result-charts.mjs";
import {finalReport} from "./final-report.mjs";
import {modelLabel, modelFields, requiresDsh} from "./models.mjs";
import {validationControls, validationSummary, coresControl, presetCores} from "./validation.mjs";
export {modelLabel} from "./models.mjs";

// Every argument is text unless it is html`` markup; extra takes an html`` attribute fragment.
const button=(label,action,symbol="arrow",cls="primary",extra="") =>
  html`<button class="button ${cls}" data-action="${action}" ${extra}>${icon(symbol)}${label}</button>`;
const link=(label,href,symbol="arrow",cls="secondary") =>
  html`<a class="button ${cls}" href="${href}">${icon(symbol)}${label}</a>`;
const note=(text,tone="blue") => html`<div class="callout ${tone}">${icon("info")}<div>${text}</div></div>`;
const heading=(title,description,extra="") => html`<div class="page-heading"><div><h1>${title}</h1><p>${description}</p></div>${extra}</div>`;
const cardTitle=(title,extra="")=>html`<div class="card-title"><h2>${title}</h2>${extra}</div>`;
const stat=(label,value,symbol="clock",cls="")=>html`<div class="stat-card ${cls}"><span class="stat-icon">${icon(symbol)}</span><div><p>${label}</p><strong>${value}</strong></div></div>`;
export const empty=(title,message,action="")=>html`<div class="empty-state">${icon("folder")}<h2>${title}</h2><p>${message}</p>${action}</div>`;
// validation.mjs returns primitive strings built with html``.
const validation=(value,title)=>trusted(validationSummary(value,title));
// Mother's preparation and the final confirmation keep their cost when the budget shrinks.
export const SHORT_DURATION_MINUTES=30;
function durationNote(minutes) {
  const value=Number(minutes);
  if(!Number.isFinite(value)||value<=0||value>=SHORT_DURATION_MINUTES) return "";
  return note(html`<strong>Durée courte pour une recherche réelle</strong><p>La préparation par la Mère et la confirmation finale gardent leur durée quand le budget diminue. Sous ${SHORT_DURATION_MINUTES} minutes, chaque arbre fait souvent un seul essai : de la largeur, sans profondeur.</p><p>L’enquête de la Mère est limitée au quart de la durée et sautée sous 28 minutes.</p>`,"amber");
}

export function shell(active,projectName="") {
  const items=[["project","Projet","folder"],["prepare","Préparation","file"],["mission","Mission","play"],
    ["results","Résultats","bars"],["history","Historique","clock"]];
  // Narrow layouts hide the link texts, so each link also carries its name.
  const current=id=>active===id?html` aria-current="page"`:"";
  const links=items.map(([id,title,symbol])=>html`<a href="#/${id}" class="nav-link ${active===id?"active":""}" aria-label="${title}"${current(id)}>${icon(symbol)}<span>${title}</span></a>`);
  const topbar=html`<header class="topbar"><a class="brand" href="#/project"><span class="brand-icon">${icon("grid")}</span>Espace de travail</a><div class="breadcrumb">${projectName?html`${projectName}<span>/</span>`:""}${items.find(i=>i[0]===active)?.[1]||"Paramètres"}</div><div class="header-actions"><button class="theme-toggle" type="button" data-action="toggle-theme" aria-label="Mode clair" title="Passer au thème clair">${icon("sun")}<span>Mode clair</span></button></div></header>`;
  const sidebar=html`<aside class="sidebar"><nav aria-label="Navigation principale">${links}</nav><div class="sidebar-bottom"><div class="engine-note"><span class="engine-glyph">F</span><div><strong>Moteur Forest</strong><small>Espace personnel · v0.2</small></div></div><a class="nav-link ${active==="settings"?"active":""}" href="#/settings" aria-label="Paramètres"${current("settings")}>${icon("settings")}<span>Paramètres</span></a></div></aside>`;
  return html`${topbar}${sidebar}<main id="main" tabindex="-1"></main>`;
}

function filesList(files,limit=12) {
  const items=files.slice(0,limit).map(f=>html`<li>${icon("file")}<span>${f.path||f.name}</span><small>${size(f.bytes??f.size)}</small></li>`);
  return html`<ul class="file-list">${items}</ul>${files.length>limit?html`<p class="muted tiny">Et ${files.length-limit} autres fichiers.</p>`:""}`;
}
export function projectView(project,uploads=[],allProjects=[],defaults={}) {
  const select=allProjects.length?html`<label class="project-picker">Projet sauvegardé<select id="project-picker"><option value="">Nouveau projet</option>${allProjects.map(p=>html`<option value="${p.id}" ${p.id===project?.id?"selected":""}>${p.name}</option>`)}</select></label>`:"";
  const attachments=project?.attachments||[];
  const source=project?html`<div class="card imported"><span class="big-icon">${icon("folder")}</span><div><h2>${project.name}</h2><p>${project.files.length} fichiers · ${size(project.total_bytes)}</p></div>${badge("ready","Importé")}</div>`:
    html`<div class="card import-card"><label class="field">Nom du projet<input id="project-name" placeholder="Mon projet" maxlength="100" autocomplete="off"></label><div id="dropzone" class="dropzone" role="group" aria-label="Déposer ou choisir les fichiers du projet"><span class="drop-icon">${icon("folder")}</span><h2>Fichier, dossier ou ZIP</h2><p>Glissez votre projet ici</p><div class="button-row">${button("Choisir des fichiers","choose-files","upload","secondary")}${button("Choisir un dossier","choose-folder","folder","ghost")}</div><small>Code C / C++ / CUDA / Fortran / Python · Dossier complet · Jusqu’à 64 Mio</small></div><input id="files-input" type="file" multiple hidden><input id="folder-input" type="file" multiple webkitdirectory hidden></div>`;
  const contents=project||uploads.length?html`<section class="card">${cardTitle("Contenu du projet",html`<span class="count">${project?.files.length||uploads.length}</span>`)}${filesList(project?.files||uploads.map(f=>({path:f.relativePath||f.name,bytes:f.size})))}${project?.ignored_files?html`<p class="muted tiny">${project.ignored_files} fichiers de cache ou métadonnées ignorés.</p>`:""}</section>`:"";
  const actions=project?html`${link("Préparer le projet","#/prepare/"+project.id,"arrow","primary")}${button("Nouveau projet","new-project","plus","secondary")}`:
    button("Importer le projet","import","arrow","primary",uploads.length?"":html`disabled`);
  const documents=[["statement","Cahier des charges","file"],["test_data","Données de test","server"]].map(([role,title,symbol])=>html`<div class="attachment-row">${icon(symbol)}<div><strong>${title}</strong><small>${project?"Facultatif":"Disponible après l’import"}</small></div><button class="button ghost small-button" data-action="attach" data-role="${role}" aria-label="Ajouter : ${title}" ${!project?"disabled":""}>Ajouter</button></div>`);
  const attached=attachments.length?html`<ul class="attachment-list">${attachments.map(a=>html`<li>${icon("check")}${a.name} <small>${size(a.bytes)}</small></li>`)}</ul>`:"";
  return html`${heading(project?"Votre projet":"Déposer votre projet","Votre code, vos tests et les informations utiles. Nous conservons une copie de l’original.",select)}<div class="columns project-columns"><section class="column">${source}${contents}<div class="action-bar">${actions}</div></section><aside class="column"><section class="card">${cardTitle("Documents complémentaires")}<p class="muted small">Cahier des charges et données de test.</p>${documents}${attached}<input id="attachment-input" type="file" hidden></section><section class="card">${cardTitle("Votre mission")}<dl class="key-values"><div><dt>${icon("settings")}Moteur</dt><dd>Forest</dd></div><div><dt>${icon("chip")}Modèle</dt><dd>${project?modelLabel(project.model,project.effort):modelLabel(defaults.model,defaults.effort)}</dd></div><div><dt>${icon("server")}Calcul</dt><dd>ROMEO</dd></div></dl></section><div class="quiet-note">${icon("lock")}<p>Vos fichiers sont conservés dans votre espace local. L’import ne lance aucun calcul.</p></div></aside></div>`;
}

// Libraries found in the sources are ticked at import; the job loads them with Spack on ROMEO.
function librariesControl(c,info={}) {
  const chosen=new Set(c.libraries||[]);
  const items=(info.libraries||[]).map(l=>html`<label class="pool-toggle"><input type="checkbox" name="libraries" value="${l.key}" ${chosen.has(l.key)?"checked":""}> ${l.label}</label>`);
  return html`<fieldset class="field library-choice"><legend>Bibliothèques externes</legend>${items}<small>Cochées d’après vos sources (#include, use, -l, find_package). Forest les charge sur ROMEO avant chaque compilation. Les en-têtes et les bibliothèques sont trouvés sans changer votre Makefile.</small></fieldset>`;
}
function field(name,label,value,extra="",hint="",type="text") {
  const control=type==="textarea"?html`<textarea name="${name}" ${extra}>${value}</textarea>`:
    html`<input type="${type}" name="${name}" value="${value}" ${extra}>`;
  return html`<label class="field">${label}${control}${hint?html`<small>${hint}</small>`:""}</label>`;
}
// Settings an HPC expert may change; the defaults suit a first mission. The block opens by
// itself when the saved contract already departs from them, so no choice stays out of sight.
function customizedSettings(c,info={}) {
  const search=c.search||{};
  const ignored=c.output_ignore_pattern||"";
  return Boolean(presetCores(c)==="custom"||(ignored&&ignored!==info.time_lines_pattern)||c.holdout_benchmark_command||c.tuned_build_command||
    (c.build_timeout_seconds!==undefined&&c.build_timeout_seconds!==300)||
    c.forest_integration||(c.generator_pool||[]).length||
    (search.algorithm&&(search.algorithm!=="ab-mcts-a"||search.distribution!=="gaussian"))||
    (c.seed!==undefined&&c.seed!==23)||(c.search_remeasure!==undefined&&c.search_remeasure!==3));
}
function advancedSettings(c,info,expert) {
  return html`<details class="advanced-settings"${customizedSettings(c,info)?html` open`:""}><summary><strong>Réglages avancés</strong><small>Pour les spécialistes du calcul haute performance. Les valeurs par défaut conviennent à une première mission.</small></summary><div class="advanced-grid"><section class="card">${cardTitle("Mesures complémentaires")}${expert}</section>${trusted(validationControls(c))}${searchControls(c,info)}</div></details>`;
}
export function prepareView(project,info={}) {
  const c=project.contract;
  if(project.missing?.some(m=>m.field==="migration")) return html`${heading("Contrat historique",project.name)}${
    note("Ce projet contient des réglages TabPFN retirés. L’original et ses missions restent consultables. Créez une copie avec le contrat courant pour préparer une nouvelle recherche.","amber")}${
    button("Créer une copie sans conseiller","migrate-project","plus","primary")}`;
  const status=project.ready?note(html`<strong>Le contrat est complet.</strong><p>Vous pouvez figer un dossier de mission. Les commandes n’ont pas encore été exécutées.</p>`,"green"):
    note(html`<strong>Vérification à compléter</strong><p>${project.missing.map(m=>m.label).join(" · ")}</p>`,"amber");
  const checks=[
    field("build_command","Compilation",c.build_command,project.language==="Python"?html`rows="3" spellcheck="false"`:html`rows="3" spellcheck="false" required`,project.language==="Python"?"Facultatif pour un programme Python sans partie compilée. Une commande par ligne.":"Une commande par ligne. Aucune commande n’est exécutée pendant la préparation.","textarea"),
    field("test_command","Tests de correction",c.test_command,html`rows="2" spellcheck="false" required`,"Commandes qui vérifient le résultat du programme. Sans tests, lancez-le sur une petite entrée, par exemple ./programme 64 10 : Forest compare aussi la sortie de chaque version mesurée à celle du code d’origine, quand cette sortie ne varie pas d’une exécution à l’autre.","textarea"),
    field("benchmark_command","Programme à mesurer",c.benchmark_command,html`spellcheck="false" placeholder="./mon_programme 512 2000" required`,"Commence par l’exécutable compilé, ou par python3 et votre script, suivi des arguments. Visez 1 à 20 secondes par exécution : la mesure est répétée de nombreuses fois."),
    field("run_timeout_seconds","Durée maximale d’une exécution (secondes)",c.run_timeout_seconds??120,html`min="1" max="3600" step="1" required`,"Au-delà, l’exécution est arrêtée et la version écartée. Une exécution longue laisse moins d’essais dans la durée de la mission.","number"),
    field("expected_result","Résultat attendu",c.expected_result,html`rows="3" required placeholder="Sortie attendue, jeu de tests, tolérance numérique…"`,"Guide les modèles. La correction est établie par la commande de test et par la comparaison de la sortie avec celle du code d’origine.","textarea"),
    field("output_files","Fichiers de résultat (facultatif)",(c.output_files||[]).join("\n"),html`rows="2" spellcheck="false" placeholder="resultats/energie.dat"`,"Un chemin par ligne, relatif au projet. Après chaque exécution mesurée, ces fichiers sont comparés à ceux du code d’origine, avec la même tolérance que la sortie.","textarea"),
    librariesControl(c,info),
    field("python_packages","Paquets Python à installer (facultatif)",(c.python_packages||[]).join("\n"),html`rows="2" spellcheck="false" placeholder="h5py"`,"Un paquet pip par ligne, avec une version facultative (numba==0.61.2). Le Python de Forest fournit déjà numpy et scipy. Les autres sont installés sur ROMEO au début de la mission.","textarea"),
    html`<label class="pool-toggle"><input type="checkbox" name="output_ignore_times" data-pattern="${info.time_lines_pattern||""}" ${c.output_ignore_pattern?"checked":""}> Ignorer les lignes qui affichent un temps</label><p class="muted small">À cocher si votre programme affiche son temps de calcul : sans cela, sa sortie change à chaque exécution et la comparaison avec l’original est impossible.</p>`,
  ];
  const expert=[
    field("output_ignore_pattern","Lignes ignorées dans la comparaison (facultatif)",c.output_ignore_pattern||"",html`spellcheck="false" maxlength="500"`,"Expression régulière Python : les lignes qui la contiennent sont retirées de la sortie de l’original et de chaque version avant comparaison. La case « Ignorer les lignes qui affichent un temps » la remplit."),
    field("holdout_benchmark_command","Charge réservée (facultatif)",c.holdout_benchmark_command||"",html`spellcheck="false" placeholder="./build/mon_programme autre-entrée"`,"Même exécutable, autres arguments. Mesurée seulement à la confirmation finale, jamais montrée aux modèles. Une version incorrecte ou nettement plus lente sur cette charge n’est pas retenue."),
    field("build_timeout_seconds","Durée maximale de compilation (secondes)",c.build_timeout_seconds??300,html`min="1" max="3600" step="1" required`,"Chaque version est recompilée entièrement dans une copie du projet.","number"),
    field("tuned_build_command","Compilation optimisée de la référence (facultatif)",c.tuned_build_command||"",html`rows="2" spellcheck="false" placeholder="make CFLAGS=-O3"`,"Compile le code d’origine avec de meilleures options. La confirmation finale rapporte aussi le gain contre cette version, sans changer le choix.","textarea"),
  ];
  const scope=field("editable_paths","Fichiers ou dossiers modifiables",c.editable_paths.join("\n"),html`rows="2" spellcheck="false" required`,"Un chemin relatif par ligne. Un dossier rend modifiables ses sources C, C++, CUDA, Fortran et Python, et ses fichiers de compilation, dont seules les options peuvent changer. Les tests, les données et les autres fichiers restent protégés.","textarea");
  const target=html`<label class="field">Cible<select name="target"><option value="cpu" ${c.target==="cpu"?"selected":""}>ROMEO · CPU</option><option value="gpu" ${c.target==="gpu"?"selected":""}${!info.connection?.targets?.includes("gpu")?" disabled":""}>ROMEO · GPU (profil requis)</option></select></label>`;
  const duration=field("duration_minutes","Durée cible (minutes)",c.duration_minutes,html`min="1" max="1440" required`,"La répartition entre recherche, analyses et confirmation sera vérifiée avant exécution.","number");
  const targetDescription=field("target_description","Matériel cible de l’optimisation",c.target_description||"",html`rows="5" maxlength="6000" placeholder="CPU, threads, mémoire, GPU éventuel…"`,"Transmis à Mother, aux chercheurs et aux analystes. Distinguez la machine visée du matériel de mesure réservé sur ROMEO.","textarea");
  const statement=field("statement","Objectif et contraintes",c.statement,html`rows="5" placeholder="Interfaces à préserver, limites mémoire, formats…"`,"Précisez les fonctions à préserver et les limites à respecter.","textarea");
  const execution=html`<section class="card">${cardTitle("Exécution")}${target}${coresControl(c)}${duration}${durationNote(c.duration_minutes)}${modelFields(c,info)}<div class="fixed-setting">${icon("refresh")}<div><strong>Mémoire neuve</strong><small>Pour chaque nouvelle mission</small></div></div></section>`;
  const save=html`<div class="sticky-actions"><span id="save-state" class="muted small">Contrat sauvegardé</span><div class="button-row"><button type="submit" class="button secondary">${icon("check")}Enregistrer le contrat</button>${button("Préparer le dossier ROMEO","prepare","arrow","primary",project.ready?html`type="button"`:html`type="button" disabled`)}</div></div>`;
  return html`${heading("Préparer la mission","Définissez ce que le programme doit faire et comment vérifier son résultat.",badge(project.state))}${status}<form id="contract-form"><div class="columns preparation-columns"><div class="column"><section class="card">${cardTitle("Contrat de vérification")}${checks}</section><section class="card">${cardTitle("Périmètre des modifications")}${scope}<p class="inline-note">${icon("lock")}Les fichiers originaux sont conservés.</p></section></div><aside class="column">${execution}<section class="card">${cardTitle("Consignes du projet")}${targetDescription}${statement}</section><section class="card connection-card">${icon("server")}<h3>Soumission ROMEO</h3><p>Le dossier est figé avant la soumission. La recherche continue sur ROMEO même si cet onglet ou le PC est fermé. Une réserve de 30 minutes complète la durée cible pour finaliser.</p></section></aside></div>${advancedSettings(c,info,expert)}${save}</form>`;
}

export function preparedView(mission,info={}) {
  const dsh=requiresDsh(mission.contract.contract||mission.contract,info.models);
  const contract=mission.contract.contract;
  const launchable=info.submission_enabled&&info.connection?.targets?.includes(mission.target)&&(!dsh||info.connection?.dsh_romeo_configured);
  const generators=(contract?.generator_pool||[]).map(m=>modelLabel(m.model,m.reasoning_effort)).join(", ")||"Modèle principal uniquement";
  const gateway=dsh?note(info.connection?.dsh_romeo_configured?"Le modèle dsh-romeo choisi et sa passerelle doivent déjà fonctionner sur ROMEO. Cette mission ne démarre ni n’arrête leur allocation.":"Configurez la connexion dsh-romeo dans romeo.json avant de lancer cette mission.","amber"):"";
  const targetDescription=contract?.target_description?html`<details><summary>Matériel cible transmis aux agents</summary><pre>${contract.target_description}</pre></details>`:"";
  // A disabled launch always says why, in words a first user can act on.
  const blocked=launchable?"":!info.submission_enabled?
    html`<strong>Lancement impossible pour l’instant : ce poste n’est pas relié à ROMEO.</strong><p>${info.submission_message||"La connexion à ROMEO n’est pas configurée."}</p><p><a href="#/settings">Configurer la connexion</a></p>`:
    !info.connection?.targets?.includes(mission.target)?
    html`<strong>Lancement impossible pour l’instant : le profil ROMEO · ${mission.target.toUpperCase()} n’est pas installé.</strong><p>Préparez une mission sur une cible configurée, ou installez ce profil.</p>`:"";
  const intro=note(html`<strong>Le dossier est sauvegardé. Aucun job n’a été soumis.</strong><p>Le code initial, les documents et le contrat sont figés dans une nouvelle mission. ${launchable?"Vous pouvez maintenant lancer la campagne sur ROMEO.":"Le lancement attend la connexion indiquée plus bas."}</p><p>Les commandes et le code s’exécuteront avec les droits de votre compte ROMEO. Importez uniquement du code de confiance ; cette version ne fournit pas de bac à sable contre du code hostile.</p>`);
  const summary=html`<dl class="key-values"><div><dt>Modèle</dt><dd>${modelLabel(mission.contract.model,mission.contract.reasoning_effort)}</dd></div><div><dt>Cible</dt><dd>ROMEO · ${mission.target.toUpperCase()}</dd></div><div><dt>Création</dt><dd>${date(mission.created)}</dd></div><div><dt>Mémoire</dt><dd>Nouvelle mission</dd></div></dl><p class="small">Recherche : ${contract?.search?.algorithm||"ab-mcts-a"} · ${contract?.search?.distribution||""}<br>Générateurs : ${generators}<br>Archive de diversité : ${contract?.evolution?.enabled?"activée":"désactivée"}<br>Recherche web : ${contract?.web_research===false?"désactivée":"activée"}${contract?.forest_integration?html`<br>Intégration finale : ${contract.forest_integration}`:""}</p>`;
  return html`${heading("Mission préparée",mission.name,badge("prepared"))}${intro}<div class="columns"><section class="card">${cardTitle("Prêt pour la prochaine étape")}${contract?.execution_validation?validation({required:contract.execution_validation}):""}${targetDescription}${summary}${durationNote(contract?.duration_minutes)}${gateway}${blocked?html`<div class="launch-blocked">${note(blocked,"amber")}</div>`:""}<div class="action-bar">${button("Lancer sur ROMEO","launch","play","primary",launchable?"":html`disabled`)}${link("Télécharger le dossier","/api/prepared/"+mission.id+"/download","download","secondary")}</div></section><section class="card">${cardTitle("Ce que contient le dossier")}<ul class="check-list"><li>${icon("check")}Le code original et ses empreintes</li><li>${icon("check")}Le contrat de compilation et de vérification</li><li>${icon("check")}Les documents joints</li></ul><p class="muted">Il ne contient pas encore de code optimisé ni de résultat de mesure.</p>${link("Revenir au projet","#/prepare/"+mission.project_id,"arrow","secondary")}</section></div>`;
}

// The original's output varies between runs: the engine cannot compare candidates with it.
const outputCheckNote=campaign=>campaign.output_check==="reference_unstable"?note(html`<strong>Comparaison des résultats désactivée</strong><p>La sortie du programme d’origine change d’une exécution à l’autre, par exemple parce qu’elle affiche un temps de calcul. Forest ne peut donc pas comparer les résultats des versions optimisées à ceux de l’original : seule votre commande de test les vérifie.</p><p>Pour la prochaine mission, cochez « Ignorer les lignes qui affichent un temps » dans la préparation.</p>`,"amber"):"";
const evidenceNote=campaign=>html`<div class="evidence-bar"><span>${icon("lock")}${campaign.mission_id?"Preuves synchronisées depuis ROMEO":"Campagne existante · consultation seule"}</span><span>${campaign.host||campaign.target} · ${date(campaign.started)}</span></div>`;
function stepper(c) {
  const complete=["confirmed","no_gain"].includes(c.state);
  const steps=[["Préparation",true],["Recherche",c.trial_count>0],["Confirmation",complete]].map(([label,done],i)=>
    html`<li class="${done?"done":"pending"}"><span class="step-dot">${done?icon("check"):i+1}</span><div><strong>${label}</strong><small>${done?"Enregistrée":"Non confirmée"}</small></div></li>`);
  return html`<ol class="stepper">${steps}</ol>`;
}
export function missionView(campaign,selected=null,showActivity=true) {
  const completed=["confirmed","no_gain"].includes(campaign.state);
  const integration=campaign.integrations||[];
  const analyses=campaign.analyses.length, decisions=campaign.decisions.length;
  const board=html`<section class="chalkboard"><header class="board-header"><div><h2>Arbres de recherche</h2><p>Chaque nœud correspond à un essai enregistré.</p></div><div class="zoom-controls"><button data-action="zoom-out" aria-label="Réduire">${icon("minus")}</button><span id="zoom-value">100 %</span><button data-action="zoom-in" aria-label="Agrandir">${icon("plus")}</button><button data-action="zoom-fit" aria-label="Réinitialiser le cadrage">${icon("fit")}</button></div></header><div class="forest-scroll"><div class="forest-canvas">${forestMarkup(campaign,selected,showActivity)}</div></div><footer class="board-legend"><span><i class="legend-node valid"></i>Correct</span><span><i class="legend-node active"></i>En cours</span><span><i class="legend-node"></i>Non confirmé</span><span><i class="legend-node invalid"></i>Incorrect</span><span><i class="legend-edge"></i>Parent d’un autre arbre ou d’une intégration</span><small>${campaign.trees.length} arbres</small></footer></section>`;
  const integrations=integration.length?html`<section class="card integration-card">${icon("code")}<div><h3>Combinaisons et intégration</h3><p>Programmes évalués séparément des arbres.</p></div>${integration.map(t=>html`<button class="button ghost small-button" data-node="${t.id}">${t.role} · ${seconds(t.seconds)}${icon("chevron")}</button>`)}</section>`:"";
  const activity=html`<section class="card">${cardTitle("Activité enregistrée")}<div class="activity-item"><span class="activity-dot green"></span><div><strong>${campaign.trial_count} essais</strong><small>${campaign.trees.reduce((n,t)=>n+t.correct_count,0)} variantes correctes dans les arbres</small></div></div><div class="activity-item"><span class="activity-dot ${campaign.best_confirmed?"green":"gray"}"></span><div><strong>Confirmation</strong><small>${campaign.final_g_status||"Non renseignée"}</small></div></div></section>`;
  const analysts=html`<section class="card">${cardTitle("Analystes",icon("users"))}<strong class="analyst-count">${analyses} bilan${analyses>1?"s":""} disponible${analyses>1?"s":""}</strong><p class="muted small">${analyses?"Le dernier bilan enregistré de chaque arbre, avec ses preuves.":"Aucun bilan d’analyste actif disponible dans cette vue."}</p>${analyses?button("Lire les analyses","show-analyses","file","ghost"):""}</section>`;
  const stop=html`<section class="card">${cardTitle("Décisions et arrêt")}<p class="decision-text">${campaign.search_stop_reason==="budget_exhausted"?"Budget de recherche atteint":campaign.search_stop_reason||"Consultez les événements enregistrés."}</p><p class="muted small">${decisions} décision${decisions>1?"s":""} de pilotage enregistrée${decisions>1?"s":""}.</p>${button("Voir les justifications","show-events","file","ghost")}</section>`;
  const record=html`<section class="card compact-card"><dl class="key-values"><div><dt>Modèle enregistré</dt><dd>${campaign.model||campaign.backend||"Non renseigné"}</dd></div><div><dt>Effort</dt><dd>${campaign.effort||"—"}</dd></div><div><dt>Machine</dt><dd>${campaign.host||"—"}</dd></div></dl></section>`;
  return html`${heading(completed?"Recherche terminée":"Suivi de la mission",html`${campaign.name} · ${campaign.trial_count} essais enregistrés`,badge(campaign.state))}${evidenceNote(campaign)}${outputCheckNote(campaign)}${campaign.truncated?note("Cette vue est limitée aux 3 000 premiers essais. Consultez le rapport complet pour la suite.","amber"):""}${stepper(campaign)}${validation(campaign.execution_validation)}<div class="columns mission-columns"><section class="column">${board}${integrations}<p id="trial-status" class="sr-only" role="status"></p><section id="trial-panel" class="card trial-panel">${cardTitle("Preuves de la variante")}<div class="empty-detail">${icon("info")}Sélectionnez un nœud pour lire son code, ses tests et ses mesures.</div></section></section><aside class="column">${activity}${searchSummary(campaign)}${analysts}${stop}${record}${link("Voir les résultats","#/results/"+campaign.id,"bars",campaign.best_confirmed?"primary":"secondary")}</aside></div><section id="events-panel" class="card events-panel" hidden></section>`;
}

export function trialPane(trial,source=null,tab="tests") {
  const tabs=[["code","Code"],["diff","Diff / référence"],["tests","Tests"],["measures","Mesures"],["analysis","Analyse"]];
  let body;
  if(tab==="code"||tab==="diff") {
    const text=source?tab==="code"?source.content:source.diff_available===false?"La référence dépasse la limite de lecture ; comparaison indisponible.":source.diff||"Aucune différence avec la référence.":"Chargement du fichier…";
    body=trial.files.length?html`<label class="source-picker">Fichier<select id="source-file">${trial.files.map(path=>html`<option ${source?.path===path?"selected":""}>${path}</option>`)}</select></label><pre class="source-code">${text}</pre>${tab==="diff"&&source?.diff_truncated?html`<p class="muted tiny">Différence tronquée à 256 Kio. Consultez les fichiers complets pour la suite.</p>`:""}`:
      html`<div class="empty-detail">Le code de cette variante n’est pas présent dans les preuves disponibles.</div>`;
  } else if(tab==="tests") {
    const verdict=trial.correct===true?"Correction vérifiée":trial.correct===false?"Le programme a échoué à la vérification":"Aucune correction confirmée";
    const evidence=validation({required:trial.execution_validation?.allocation?.required,
      allocation:trial.execution_validation?.allocation,evidence:trial.execution_validation},"Validation de cette variante");
    body=html`<div class="detail-status">${badge(trial.state)}<span>${verdict}</span></div>${trial.reason?html`<p class="reason">${trial.reason}</p>`:""}${evidence}<dl class="key-values small"><div><dt>Phase</dt><dd>${trial.phase}</dd></div><div><dt>Commit</dt><dd><code>${short(trial.commit)||"—"}</code></dd></div></dl>${trial.evaluations.length?html`<details><summary>Preuves de vérification (${trial.evaluations.length})</summary><pre>${safeJSON(trial.evaluations)}</pre></details>`:""}`;
  } else if(tab==="measures") {
    body=html`<div class="mini-stats">${stat("Temps moyen",seconds(trial.seconds))}${stat("Échantillons",String(trial.times.length),"bars")}</div>${trial.times.length?html`<ol class="samples">${trial.times.map(t=>html`<li>${seconds(t)}</li>`)}</ol>`:html`<p class="muted">Aucune mesure disponible pour cette variante.</p>`}<p class="muted tiny">Ces mesures d’essai ne remplacent pas la confirmation finale.</p>`;
  } else {
    const origin=safeJSON({search_parent:trial.parent,delegation_parent:trial.delegation_parent,base_source_id:trial.base_source_id,base_commit:trial.base_commit,transformations:trial.transformations,sources:trial.sources,advice_ids:trial.advice_ids,control_decision_id:trial.control_decision_id});
    body=html`<h3>Hypothèse du générateur</h3><p class="hypothesis">${trial.hypothesis||"Aucune hypothèse enregistrée."}</p><details><summary>Origine du code, transformations et preuves</summary><pre>${origin}</pre></details><p class="muted tiny">Une hypothèse de génération n’est pas un rapport d’analyste.</p>`;
  }
  const generator=trial.generator?.model?html`<p class="muted small">Générateur : ${modelLabel(trial.generator.model,trial.generator.reasoning_effort)}</p>`:"";
  const tablist=tabs.map(([id,label])=>html`<button role="tab" id="trial-tab-${id}" aria-controls="trial-tabpanel" aria-selected="${tab===id?"true":"false"}" class="${tab===id?"active":""}" data-tab="${id}">${label}</button>`);
  return html`${cardTitle("Variante "+short(trial.id),badge(trial.state))}${generator}<div class="tabs" role="tablist" aria-label="Preuves de la variante">${tablist}</div><div class="tab-content" role="tabpanel" id="trial-tabpanel" aria-labelledby="trial-tab-${tab}">${body}</div>`;
}

export function resultsView(c) {
  const confirmed=!!c.best_confirmed;
  const noGain=c.state==="no_gain";
  const baseline=!!c.best_confirmed?.is_baseline;
  const download=kind=>"/api/campaigns/"+c.id+"/download/"+kind;
  const stats=html`<div class="stat-grid">${stat("Temps de référence",seconds(c.reference_seconds))}${stat("Version retenue",seconds(c.seconds),"clock",confirmed?"gain":"")}${stat("Accélération",speedup(c.speedup),"bars",confirmed&&!noGain?"gain":"")}</div>`;
  const conditions=html`<section class="card">${cardTitle("Conditions de comparaison")}<dl class="key-values"><div><dt>${icon("server")}Machine</dt><dd>${c.host||"—"}</dd></div><div><dt>${icon("chip")}Architecture</dt><dd>${c.machine||"—"}</dd></div><div><dt>${icon("code")}Compilateur</dt><dd>${c.compiler||"—"}</dd></div><div><dt>${icon("bars")}Confirmation</dt><dd>${c.confirmation_repetitions||"—"} répétitions prévues</dd></div></dl><details><summary>Identité du protocole</summary><code class="break">${c.protocol_id||"—"}</code></details><p class="muted tiny">Les temps sont comparables pour la même cible, les mêmes entrées et le même protocole.</p></section>`;
  const code=c.downloads.code?html`<a href="${download("code")}">${icon("folder")}<span><strong>${baseline?"Projet initial confirmé":"Projet confirmé"}</strong><small>Archive du projet retenu</small></span>${icon("download")}</a>`:
    html`<div class="delivery-disabled">${icon("lock")}Aucun projet confirmé disponible</div>`;
  const report=c.downloads.report?html`<a href="${download("report")}">${icon("file")}<span><strong>Rapport de fin</strong><small>Le rapport de cette page, au format Markdown</small></span>${icon("download")}</a>`:"";
  const csv=c.downloads.csv?html`<a href="${download("csv")}">${icon("bars")}<span><strong>Mesures CSV</strong><small>Essais, états et temps enregistrés</small></span>${icon("download")}</a>`:
    html`<p class="muted small">Consultez l’export Forest complet : plus de 3 000 essais.</p>`;
  const actions=html`${c.downloads.code?link(baseline?"Télécharger le code initial":"Télécharger le projet",download("code"),"download","primary"):""}${link("Examiner les variantes","#/mission/campaign/"+c.id,"code","secondary")}${link("Nouvelle mission","#/project/new","plus","ghost")}`;
  return html`${heading("Votre résultat",c.name,badge(c.state))}${outputCheckNote(c)}${validation(c.execution_validation)}${confirmed?"":note(html`<strong>Aucun résultat final confirmé.</strong><p>Les essais restent consultables. Aucun gain ni code optimisé n’est annoncé.</p>`,"amber")}${stats}${resultCharts(c)}${finalReport(c.final_report)}<div class="columns">${conditions}<section class="card">${cardTitle("Livrables")}<div class="download-list">${code}${report}${csv}</div></section></div><div class="action-bar">${actions}</div>`;
}

function historyPagination(page) {
  const pageButton=(number,label,extra="")=>html`<button class="button ghost small-button" type="button" data-action="history-page" data-page="${number}" ${extra}>${label}</button>`;
  const numbers=page.numbers.map((number,index)=>html`${index&&number>page.numbers[index-1]+1?html`<span class="page-gap" aria-hidden="true">…</span>`:""}${
    pageButton(number,String(number),html`aria-label="Page ${number}"${number===page.page?html` aria-current="page"`:""}`)}`);
  const sizes=HISTORY_PAGE_SIZES.map(count=>html`<option value="${count}"${count===page.pageSize?" selected":""}>${count}</option>`);
  const previous=pageButton(page.page-1,icon("chevron"),html`aria-label="Page précédente"${page.page===1?" disabled":""}`);
  const next=pageButton(page.page+1,icon("chevron"),html`aria-label="Page suivante"${page.page===page.pages?" disabled":""}`);
  return html`<footer class="history-pagination"><p id="history-range" role="status">${page.start}–${page.end} sur ${page.total} résultat${page.total>1?"s":""}</p><label class="page-size">Par page <select id="history-page-size">${sizes}</select></label><nav aria-label="Pages de l’historique">${previous}${numbers}${next}</nav></footer>`;
}

export function historyView(records,filter="",query="",currentPage=1,pageSize=10) {
  const page=historyPage(records,filter,query,currentPage,pageSize), rows=page.rows;
  const filters=[["completed","Terminée"],["queued","En file ROMEO"],["running","Recherche en cours"],
    ["collecting","Récupération des résultats"],["failed","Interrompue"],["confirmed","Gain confirmé"],
    ["no_gain","Aucun gain confirmé"],["prepared","Prête à transférer"],["needs_input","À compléter"],
    ["ready","Contrat prêt"],["unconfirmed","Non confirmé"]];
  const origin=r=>r.kind==="campaign"?r.host||"Campagne importée":r.kind==="prepared"?"Dossier local · non soumis":
    r.kind==="mission"?"ROMEO · "+(r.job_id||"soumission"):"Projet local";
  const row=r=>{
    const verb=r.kind==="project"?"Compléter":"Ouvrir";
    return html`<tr><td><div class="project-cell">${icon(r.kind==="project"?"folder":"file")}<div><strong>${r.name}</strong><small>${date(r.started||r.created)}</small></div></div></td><td>${badge(r.state)}</td><td><span class="muted small">${origin(r)}</span></td><td class="table-speed">${speedup(r.speedup)}</td><td><a class="button ghost small-button" href="${routeFor(r)}" aria-label="${verb} : ${r.name}">${verb}${icon("chevron")}</a></td></tr>`;
  };
  // aria-label, not .sr-only text: an absolute box in the scrolled table would widen narrow pages.
  const table=rows.length?html`<section class="card table-card"><div class="table-scroll"><table><thead><tr><th>Projet</th><th>État</th><th>Origine</th><th>Résultat</th><th aria-label="Action"></th></tr></thead><tbody>${rows.map(r=>row(r))}</tbody></table></div>${historyPagination(page)}</section>`:
    empty("Aucune mission trouvée",records.length?"Essayez un autre filtre.":"Importez votre premier projet pour préparer une mission.",link("Déposer un projet","#/project/new","plus","primary"));
  const toolbar=html`<div class="history-toolbar"><label class="search-field">${icon("search")}<input id="history-search" placeholder="Rechercher un projet" aria-label="Rechercher un projet" value="${query}"></label><label class="sr-only" for="history-filter">Filtrer par état</label><select id="history-filter"><option value="">Tous les états</option>${filters.map(([v,l])=>html`<option value="${v}" ${filter===v?"selected":""}>${l}</option>`)}</select></div>`;
  return html`${heading("Historique des missions","Vos projets, leurs résultats et les preuves conservées.",link("Nouveau projet","#/project/new","plus","primary"))}${toolbar}${table}<p class="bottom-note">${icon("refresh")}Chaque nouvelle mission possède son propre dossier et sa mémoire. Les campagnes existantes sont consultées en lecture seule.</p>`;
}

// The ROMEO connection assistant: the login is the only answer a first user must give.
function connectionCard(connection,tested) {
  if(!connection) return "";
  const v=connection.values||{};
  const derived=Object.keys(connection.templates||{});
  const path=(name,label,hint="")=>field(name,label,v[name]||"",html`autocomplete="off" spellcheck="false"${derived.includes(name)?html` data-template="${connection.templates[name]}"`:""}`,hint);
  const checks=tested?html`<h3 class="connection-result">Résultat du test</h3><ul class="connection-checks">${tested.checks.map(c=>html`<li class="${c.ok?"ok":"failed"}">${badge(c.ok?"valid":"incorrect",c.ok?"OK":"À corriger")}<div><strong>${c.label}</strong>${c.detail?html`<small>${c.detail}</small>`:""}</div></li>`)}</ul>${
    Object.keys(tested.suggestions||{}).length?html`<p class="muted small">Valeurs observées sur ROMEO : ${Object.values(tested.suggestions).join(" · ")}</p><div class="button-row">${button("Utiliser ces valeurs","apply-connection-suggestions","check","secondary")}</div>`:""}`:"";
  const problem=connection.connector_problem?note(html`<strong>Connecteur ROMEO introuvable dans ce fichier</strong><p>${connection.connector_problem} Installez le connecteur ROMEO dans Codex sur ce poste, ou indiquez le fichier config.toml qui le déclare.</p>`,"amber"):"";
  return html`<section class="card connection-card">${cardTitle("Connexion à ROMEO",badge(connection.exists?"ready":"needs_input",connection.exists?"Enregistrée":"À configurer"))}<form id="connection-form" novalidate><label class="field">Identifiant ROMEO<input name="login" value="${v.login||""}" required pattern="[a-z][a-z0-9._\\-]{0,31}" autocomplete="username" spellcheck="false" placeholder="ex. jdupont"><small>Votre nom d’utilisateur sur ROMEO. Les chemins ci-dessous en sont déduits.</small></label>${path("codex_config","Fichier du connecteur ROMEO sur ce poste","Configuration Codex qui déclare le connecteur ROMEO. Par défaut : "+(connection.default_codex_config||""))}${problem}<details class="advanced-settings"><summary><strong>Chemins sur ROMEO</strong><small>Déduits de l’identifiant. À changer seulement si Forest est installé ailleurs.</small></summary><div class="connection-paths">${path("base_dir","Dossier de travail des missions")}${path("codex_home","Profil Codex sur ROMEO")}${path("python","Python de Forest")}${path("codex","Client Codex")}${field("spack_packages","Paquets Spack chargés dans les jobs",(v.spack_packages||[]).join("\n"),html`rows="3" spellcheck="false"`,"Compilateur GCC et MAQAO vérifiés sur ROMEO. Une empreinte par ligne.","textarea")}</div></details><fieldset class="connection-dsh"><legend>Modèle DeepSeek sur ROMEO</legend>${path("dsh_base_url","Adresse de la passerelle","Remplie par le test de connexion. Laissez vide pour n’utiliser que les modèles OpenAI.")}${path("dsh_api_key_file","Fichier de clé sur ROMEO","Forest lit la clé sur ROMEO. Elle ne transite pas par ce poste.")}</fieldset><div class="button-row"><button class="button primary" type="submit">${icon("check")}Enregistrer</button>${button("Tester la connexion","test-connection","refresh","secondary",connection.exists?"":html`disabled`)}</div><p class="muted small">Le test lit des dossiers sur ROMEO avec votre connecteur. Il ne lance aucun job. Le fichier est enregistré dans ${connection.path}. L’ancien est gardé à côté (.previous).</p></form>${checks}</section>`;
}

export function settingsView(info,campaignCount,connection=null,tested=null) {
  const dsh=info.connection?.dsh_romeo_configured;
  const models=(info.models||[]).map(m=>html`<li>${icon("chip")}<div class="model-details"><strong>${m.label}</strong><div class="model-efforts" role="group" aria-label="Efforts disponibles">${m.efforts.map(effort=>html`<span>${effort}</span>`)}</div></div></li>`);
  const romeo=html`<section class="card">${cardTitle("Exécution sur ROMEO")}<dl class="key-values"><div><dt>Connexion</dt><dd>${badge(info.submission_enabled?"ready":"needs_input",info.submission_enabled?"Configurée":"À configurer")}</dd></div><div><dt>dsh-romeo</dt><dd>${badge(dsh?"ready":"needs_input",dsh?"Configuré":"À configurer")}</dd></div><div><dt>Campagnes consultables</dt><dd>${campaignCount}</dd></div><div><dt>Cibles configurées</dt><dd>${(info.connection?.targets||[]).join(", ")||"Aucune"}</dd></div></dl><p>${info.submission_message}</p><p class="muted small">DeepSeek, Kimi K3.1 Pro, Amazon Ergo : configurer la passerelle dsh-romeo et démarrer le modèle séparément. Forest ne réserve pas ses GPU.</p></section>`;
  return html`${heading("Paramètres","Modèle choisi par mission et connexion distante.")}${connectionCard(connection,tested)}<div class="columns"><section class="card">${cardTitle("Modèles disponibles")}<ul class="model-list">${models}</ul><p class="muted small">Le choix et l’effort s’appliquent à tous les rôles de la mission.</p></section>${romeo}</div>${note(html`<strong>Exécution indépendante du PC</strong><p>Après soumission, le contrôleur et les appels au modèle tournent dans le job ROMEO. Au retour dans l’application, le suivi reprend et récupère les résultats. Les identifiants des fournisseurs restent dans le stockage privé distant.</p>`)}`;
}

// A primitive string because tests read it with assert.match; app.mjs renders it with trusted().
export function remoteMissionView(mission,campaign) {
  const p=mission.progress||{};
  const finished=["completed","failed","cancelled","recovery_required"].includes(mission.state);
  const actions=html`${button("Actualiser","retry","refresh","secondary")}${["recovery_required","failed"].includes(mission.state)?button("Reprendre le suivi","resume-tracking","refresh","secondary"):""}${
    !finished?button(mission.stop_requested_at?"Arrêt demandé":"Arrêter et confirmer","stop","pause","secondary",mission.stop_requested_at?html`disabled`:""):""}${
    mission.campaign_id?link("Voir les résultats","#/results/"+mission.campaign_id,"bars","secondary"):""}`;
  const status=html`<section class="card"><div class="card-title"><h2>${mission.name}</h2>${badge(mission.state)}</div><dl class="key-values"><div><dt>Job ROMEO</dt><dd>${mission.job_id||"En préparation"}</dd></div><div><dt>Modèle</dt><dd>${modelLabel(mission.model,mission.effort)}</dd></div><div><dt>Machine</dt><dd>${p.host||"En attente"}</dd></div><div><dt>Dernière synchronisation</dt><dd>${date(mission.synced_at)}</dd></div></dl>${mission.last_error?note(mission.last_error,"amber"):""}${mission.sync_error?note("Synchronisation retardée. Les dernières preuves reçues restent visibles ; une nouvelle récupération sera tentée automatiquement.","amber"):""}<div class="button-row">${actions}</div></section>`;
  const stopping=mission.stop_requested_at?note("La demande est conservée. Les essais déjà admis se terminent, puis Forest prépare et confirme le résultat. La livraison reste soumise à une confirmation réussie."):"";
  const detail=campaign?missionView(campaign,null,!finished):
    html`${validation({required:mission.execution_validation})}${empty("La mission est prise en charge","Le suivi est sauvegardé. Vous pouvez fermer cet écran ; le job continuera sur ROMEO une fois soumis.")}`;
  return String(html`${status}${stopping}${detail}<p class="bottom-note">Suivi automatique toutes les 10 secondes. La compilation, les tests et la confirmation utilisent le même contrat figé.</p>`);
}

export function eventsView(c,analyses=false) {
  const data=analyses?c.analyses:[...(c.closure_history||[]),...c.decisions,...c.events];
  const items=data.length?data.map((event,index)=>html`<details class="event-item" ${index===0?"open":""}><summary><span>${event.kind||event.action||event.role||"Preuve enregistrée"}</span><small>${date(event.created||event.created_at)}</small></summary><pre>${safeJSON(event)}</pre></details>`):
    html`<p class="muted">Aucune preuve de ce type dans cette campagne.</p>`;
  const title=analyses?"Rapports d’analyste":"Événements et décisions";
  // app.mjs moves focus to this button when the panel opens; its name says what it closes.
  return html`${cardTitle(title,button("Fermer","hide-events","close","ghost",html`aria-label="Fermer : ${title}"`))}${items}`;
}
