import test from "node:test";
import assert from "node:assert/strict";
import {escapeHTML, seconds, speedup, finite, routeFor, errorMessage} from "../src/hpc_forest/webapp/static/helpers.mjs";
import {layoutTree, forestMarkup} from "../src/hpc_forest/webapp/static/graph.mjs";
import {missionView, resultsView, trialPane, preparedView, prepareView, settingsView} from "../src/hpc_forest/webapp/static/views.mjs";
import {modelFields,effortSelection,requiresDsh} from "../src/hpc_forest/webapp/static/models.mjs";
import {searchControls,searchFormValues,searchSummary} from "../src/hpc_forest/webapp/static/search.mjs";
import {historyPage} from "../src/hpc_forest/webapp/static/history.mjs";
import {timeComparison,trialOutcomes,outcomeChart} from "../src/hpc_forest/webapp/static/result-charts.mjs";
import {finalReport} from "../src/hpc_forest/webapp/static/final-report.mjs";

test("Source and user text cannot become executable markup",()=>{
  assert.equal(escapeHTML('<script x="a">&'),"&lt;script x=&quot;a&quot;&gt;&amp;");
  const html=trialPane({id:"a",state:"valid",files:["src/main.cpp"]},
    {path:"src/main.cpp",content:'<script>alert("bad")</script>'},"code");
  assert(!html.includes("<script>"));
  assert(html.includes("&lt;script&gt;"));
});

test("Missing or invalid measurements never become a speedup",()=>{
  for(const value of [null,undefined,NaN,Infinity,false,"1.2"]) {
    assert.equal(seconds(value),"—"); assert.equal(speedup(value),"—"); assert(!finite(value));
  }
  assert.equal(seconds(0),"0 µs");
  assert.equal(speedup(2),"2 ×");
});

test("Tree edges follow search parents, not delegation parents",()=>{
  const nodes=[{id:"a",trial_id:"qa",parent:null,delegation_parent:"R/T1"},
    {id:"b",trial_id:"qb",parent:"qa"},{id:"c",trial_id:"qc",parent:"outside"}];
  const layout=layoutTree(nodes);
  assert.equal(layout.points[1].parentId,"a");
  assert(layout.points[1].y>layout.points[0].y);
  assert(layout.points[2].missingParent);
  assert.equal(layout.points[2].parentId,null);
  const noAliases=layoutTree([{id:"a"},{id:"b"}]);
  assert(noAliases.points.every(n=>n.parentId===null));
});

test("Malformed cycles terminate, and empty trees invent no trials",()=>{
  const cycle=layoutTree([{id:"a",parent:"b"},{id:"b",parent:"a"}]);
  assert(cycle.warnings.includes("cycle"));
  assert(!forestMarkup({trees:[]}).includes("data-node"));
  assert(!forestMarkup({trees:[{id:"T1",subject:"test",nodes:[],correct_count:0}]}).includes("data-node"));
});

test("Dense tree levels reserve nonoverlapping labels, including long timings",()=>{
  const nodes=Array.from({length:30},(_,i)=>({id:"n"+i,parent:i<10?null:"n"+(i%10),
    seconds:[.004131,.000001,1234567.891,null][i%4]}));
  const layout=layoutTree(nodes);
  for(const point of layout.points) {
    assert(point.x-point.labelWidth/2>=0);
    assert(point.x+point.labelWidth/2<=layout.width);
    assert(point.y+41<=layout.height);
    for(const other of layout.points) {
      if(point.y===other.y&&point.x<other.x)
        assert(point.x+point.labelWidth/2<other.x-other.labelWidth/2);
    }
  }
  const html=forestMarkup({trees:[{id:"T",subject:"dense",nodes,correct_count:0}]});
  assert(html.includes("min-width:"+layout.width+"px"));
});

test("History pages cover every match exactly once and clamp stale page numbers",()=>{
  const records=Array.from({length:53},(_,i)=>({id:String(i),name:"Projet "+i,
    state:i%2?"confirmed":"no_gain"}));
  const pages=Array.from({length:6},(_,i)=>historyPage(records,"","",i+1).rows);
  assert.deepEqual(pages.flat().map(r=>r.id),records.map(r=>r.id));
  const last=historyPage(records,"","",99);
  assert.equal(last.page,6); assert.equal(last.start,51); assert.equal(last.end,53);
  const filtered=historyPage(records,"confirmed","  PROJET 1  ",1);
  assert.deepEqual(filtered.rows.map(r=>r.id),["1","11","13","15","17","19"]);
  assert.equal(filtered.total,6);
  assert.equal(historyPage(records,"confirmed","missing",10).start,0);
  assert.equal(historyPage(records,"","",NaN).page,1);
  assert.equal(historyPage(records,"","",1,25).rows.length,25);
  assert.equal(historyPage(records,"","",1,50).rows.length,50);
});

test("Comparison charts require confirmed finite measurements and expose slowdowns",()=>{
  const confirmed={best_confirmed:{},reference_seconds:.02,seconds:.01};
  const html=timeComparison(confirmed);
  assert(html.includes("50 % de temps en moins"));
  assert(html.includes('width:50%'));
  assert(timeComparison({...confirmed,seconds:.03}).includes("50 % de temps en plus"));
  assert(timeComparison({...confirmed,seconds:.02}).includes("Durée identique"));
  assert(timeComparison({...confirmed,best_confirmed:{is_baseline:true}}).includes("Code initial conservé"));
  for(const invalid of [{...confirmed,best_confirmed:null},{...confirmed,seconds:Infinity},
    {...confirmed,reference_seconds:0},{...confirmed,seconds:null}]) {
    assert(!timeComparison(invalid).includes('class="comparison-bar '));
  }
});

test("Trial charts keep absent verdicts separate and disclose truncated evidence",()=>{
  const campaign={trial_count:7,trees:[{nodes:[
    {id:"a",correct:true},{id:"b",correct:false},{id:"c",correct:null},
    {id:"d",state:"infrastructure_error"}]}],integrations:[{id:"a",correct:true}]};
  const {counts,total,recorded}=trialOutcomes(campaign);
  assert.deepEqual(counts.map(c=>c.count),[1,1,2]);
  assert.equal(total,4); assert.equal(recorded,7);
  assert(outcomeChart(campaign).includes("Aperçu : 4 essais sur 7"));
  assert(!outcomeChart({trees:[]}).includes("<circle"));
});

test("Campaign view distinguishes no analyst evidence and no final gain",()=>{
  const campaign={id:"a",name:"case",state:"unconfirmed",trial_count:0,trees:[],integrations:[],
    analyses:[],decisions:[],downloads:{code:false,report:false,csv:true}};
  assert(missionView(campaign).includes("Aucun bilan d’analyste actif"));
  const html=resultsView(campaign);
  assert(html.includes("Aucun résultat final confirmé"));
  assert(!html.includes("/download/code"));
  assert(!html.includes("Gain confirmé par"));
});

test("The end report lays out the blocks the server filled and words nothing itself",()=>{
  const report={state:"no_gain",verdict:"Aucun gain confirmé",summary:"Résumé <b>",sections:[
    {title:"Résultat",wide:false,blocks:[{kind:"fields",rows:[{label:"Commit",value:"abc<1>",code:true},
      {label:"Temps",value:"5 ms",code:false}]}]},
    {title:"Arbres",wide:true,blocks:[{kind:"table",columns:["Arbre","Essais"],numeric:[1],rows:[["T1","8"]]},
      {kind:"later",text:"ignored"}]},
    {title:"Texte",wide:false,blocks:[{kind:"list",title:"Liste",items:["a","b"]},{kind:"quote",title:"",text:"q"},
      {kind:"note",text:"n"}]}]};
  const html=String(finalReport(report));
  assert(html.includes('<section class="card final-report" aria-labelledby="final-report-title">'));
  assert(html.includes('<h2 id="final-report-title">Rapport de fin</h2><span class="badge gray"><i></i>Aucun gain confirmé</span>'));
  assert(html.includes('<p class="report-summary">Résumé &lt;b&gt;</p>'));
  assert(html.includes('<section class="report-section"><h3>Résultat</h3><dl class="key-values">'));
  assert(html.includes("<dt>Commit</dt><dd><code>abc&lt;1&gt;</code></dd>"));
  assert(html.includes("<dt>Temps</dt><dd>5 ms</dd>"));
  assert(html.includes('<section class="report-section wide"><h3>Arbres</h3>'));
  assert(html.includes('<th>Arbre</th><th class="numeric">Essais</th>'));
  assert(html.includes('<td>T1</td><td class="numeric">8</td>'));
  assert(html.includes('<h4>Liste</h4><ul class="report-list"><li>a</li><li>b</li></ul>'));
  assert(html.includes('</ul><blockquote class="report-quote">q</blockquote><p class="report-note">n</p>'));
  assert(!html.includes("ignored")&&!html.includes("undefined"));
  assert.equal(String(finalReport(null)),""); assert.equal(String(finalReport(undefined)),"");
  const campaign={id:"a",name:"case",state:"no_gain",trial_count:0,trees:[],integrations:[],analyses:[],
    decisions:[],downloads:{code:false,report:true,csv:true},final_report:report};
  const page=String(resultsView(campaign));
  assert(page.indexOf('id="outcomes-title"')<page.indexOf('id="final-report-title"'));
  assert(page.indexOf('id="final-report-title"')<page.indexOf("Livrables"));
  assert(page.includes('href="/api/campaigns/a/download/report"')&&page.includes("<strong>Rapport de fin</strong>"));
  assert(!String(resultsView({...campaign,final_report:null})).includes("final-report"));
});

test("Project preparation never links to a running campaign",()=>{
  assert.equal(routeFor({id:"one",kind:"project"}),"#/prepare/one");
  assert.equal(routeFor({id:"two",kind:"prepared"}),"#/mission/prepared/two");
  assert.equal(routeFor({id:"three",kind:"campaign"}),"#/mission/campaign/three");
});

test("Mixing is explicit and preserves primary model effort",()=>{
  const base={model:"gpt-6-luna",reasoning_effort:"max",search_policy:"ab-mcts-a/beta"};
  assert.deepEqual(searchFormValues(base).generator_pool,[]);
  const mixed=searchFormValues({...base,mix_generators:"on","generator_gpt-6-luna":"on",
    "generator_effort_gpt-6-luna":"max","generator_gpt-6.1-sol":"on",
    "generator_effort_gpt-6.1-sol":"high",diversity_archive:"on"});
  assert.deepEqual(mixed.generator_pool,[{model:"gpt-6-luna",reasoning_effort:"max"},
    {model:"gpt-6.1-sol",reasoning_effort:"high"}]);
  assert.deepEqual(mixed.search,{algorithm:"ab-mcts-a",distribution:"beta"});
  assert.equal(mixed.evolution.enabled,true);
  assert(!("mix_generators" in mixed));
  assert.throws(()=>searchFormValues({...base,mix_generators:"on"}),/au moins un modèle/);
  assert.throws(()=>searchFormValues({...base,mix_generators:"on","generator_gpt-6-luna":"on",
    "generator_effort_gpt-6-luna":"max"}),/modèle principal seul/);
});
test("Mother can keep the control model while the trees use another one",()=>{
  const base={model:"gpt-6-luna",reasoning_effort:"max",search_policy:"ab-mcts-a/gaussian"};
  const trees=searchFormValues({...base,mix_generators:"on","generator_gpt-6.1-sol":"on",
    "generator_effort_gpt-6.1-sol":"low"});
  assert.deepEqual(trees.generator_pool,[{model:"gpt-6.1-sol",reasoning_effort:"low"}]);
  const lighter=searchFormValues({...base,mix_generators:"on","generator_gpt-6-luna":"on",
    "generator_effort_gpt-6-luna":"low"});
  assert.deepEqual(lighter.generator_pool,[{model:"gpt-6-luna",reasoning_effort:"low"}]);
  const html=searchControls({...base,generator_pool:[{model:"gpt-6.1-sol",reasoning_effort:"low"}]},
    {models:[{id:"gpt-6-luna",label:"GPT-6 Luna",efforts:["low","max"]},
      {id:"gpt-6.1-sol",label:"GPT-6.1 Sol",efforts:["low","max"]}]});
  assert(html.includes('name="generator_gpt-6.1-sol" data-generator="gpt-6.1-sol" checked'));
  assert(!html.includes('name="generator_gpt-6-luna" data-generator="gpt-6-luna" checked'));
  assert(html.includes("Mother, sa critique, les analystes"));
});

test("Optional sampler stays disabled without remote prerequisites and diagnostics escape data",()=>{
  const controls=searchControls({model:"gpt-6-luna",target:"cpu"},{});
  assert(controls.includes('value="ab-mcts-m" disabled'));
  assert(!controls.includes('name="mix_generators" checked'));
  const html=searchSummary({search_diagnostics:{policy:"<script>",trees:[],models:[
    {model:"<img onerror=alert(1)>",admitted:2,correct:1,unscored:1,best_seconds:0.2}]}});
  assert(!html.includes("<script>")&&!html.includes("<img"));
  assert(html.includes("&lt;script&gt;"));
});

test("Retired TabPFN has no controls; historical evidence remains readable",()=>{
  const base={model:"gpt-6-luna",reasoning_effort:"max",target:"cpu"};
  const configured=searchFormValues(base);
  assert(!Object.hasOwn(configured,"advisor"));
  assert.equal(configured.model,"gpt-6-luna");
  assert.equal(configured.reasoning_effort,"max");
  assert.deepEqual(configured.search,{algorithm:"ab-mcts-a",distribution:"gaussian"});
  assert(!searchControls(base,{}).includes('name="tabpfn_advisor"'));
  const html=searchControls({...base,advisor:{enabled:true}},{connection:{advisor_targets:["cpu"]}});
  assert(!html.includes('name="tabpfn_advisor"'));
  const result=searchSummary({search_diagnostics:{policy:"ab-mcts-a",trees:[],models:[]},
    advisor:{enabled:true,scope:"treequest_parent_proposals",calls:2,reorders:1,seconds:1.2,last_status:"<script>"}});
  assert(result.includes("2 appels")&&result.includes("1 choix de parent modifiés"));
  assert(!result.includes("<script>"));
  assert(searchSummary({search_diagnostics:{policy:"ab-mcts-a",trees:[],models:[]},
    advisor:{enabled:true,calls:0}}).includes("Aucun avis émis"));
});

const deepseek="dsh-deepseek-v4.1-flash-1017-1m";
const newModels=[
  {id:"gpt-6.1-terra",label:"GPT-6.1 Terra",efforts:["low","high","max","ultra"],provider:"openai",default_effort:"max"},
  {id:deepseek,label:"DeepSeek · ROMEO",efforts:["none","low","high","max"],provider:"dsh-romeo",default_effort:"max"}
];
test("Model controls use provider-specific efforts and preserve compatible selections",()=>{
  assert.equal(effortSelection(deepseek,"ultra",newModels).value,"max");
  assert.equal(effortSelection(deepseek,"none",newModels).value,"none");
  assert.equal(effortSelection("gpt-6.1-terra","high",newModels).value,"high");
  const html=modelFields({model:deepseek,reasoning_effort:"none"},{models:newModels});
  assert(html.includes('optgroup label="ROMEO · dsh-romeo"'));
  assert(html.includes('value="none" selected'));
  assert(!html.includes('value="ultra"'));
  assert(html.includes("dsh_romeo.base_url"));
});
test("New models participate in the generator pool without a hardcoded list",()=>{
  const data=searchFormValues({model:deepseek,reasoning_effort:"none",mix_generators:"on",
    ["generator_"+deepseek]:"on",["generator_effort_"+deepseek]:"none",
    "generator_gpt-6.1-terra":"on","generator_effort_gpt-6.1-terra":"ultra"});
  assert.deepEqual(data.generator_pool,[{model:deepseek,reasoning_effort:"none"},
    {model:"gpt-6.1-terra",reasoning_effort:"ultra"}]);
  assert(!("generator_gpt-6.1-terra" in data));
  assert(requiresDsh(data,newModels));
  assert(requiresDsh({...data,model:"gpt-6.1-terra"},newModels));
});
test("Prepared DeepSeek mission requires the gateway configuration before launch",()=>{
  const contract={model:deepseek,reasoning_effort:"high",generator_pool:[]};
  const mission={id:"one",name:"Fixture",project_id:"project",target:"cpu",contract:{...contract,contract}};
  const info={models:newModels,submission_enabled:true,connection:{targets:["cpu"]}};
  assert(preparedView(mission,info).includes('data-action="launch" disabled'));
  assert(preparedView(mission,info).includes("Configurez la connexion dsh-romeo"));
  info.connection.dsh_romeo_configured=true;
  assert(!preparedView(mission,info).includes('data-action="launch" disabled'));
});

test("API errors name the invalid fields instead of showing objects", () => {
  assert.equal(errorMessage({error: "Projet ou mission introuvable."}), "Projet ou mission introuvable.");
  assert.equal(errorMessage({detail: [{loc: ["query", "path"], msg: "Field required"}]}), "Requête invalide : path.");
  assert.equal(errorMessage({detail: [{msg: "Field required"}]}), "Requête invalide.");
  assert.equal(errorMessage({detail: "Not Found"}), "Not Found");
  assert.equal(errorMessage(null), "L’action n’a pas abouti.");
});

test("Measurement settings reach the contract as numbers and keep their historical defaults",()=>{
  const controls=searchControls({model:"gpt-6-luna",target:"cpu"},{});
  assert(controls.includes('name="search_remeasure" value="3" min="0" max="20" required'));
  assert(controls.includes('name="seed" value="23" min="0" max="1000000000" required'));
  const chosen=searchControls({model:"gpt-6-luna",target:"cpu",seed:29,search_remeasure:0},{});
  assert(chosen.includes('name="search_remeasure" value="0"')&&chosen.includes('name="seed" value="29"'));
  const values=searchFormValues({model:"gpt-6-luna",reasoning_effort:"max",seed:"777",search_remeasure:"0"});
  assert.equal(values.seed,777);
  assert.equal(values.search_remeasure,0);
  assert(!("seed" in searchFormValues({model:"gpt-6-luna",reasoning_effort:"max"})));
});

test("The holdout workload and the tuned reference build are optional contract fields",()=>{
  const contract={build_command:"make",test_command:"make test",benchmark_command:"./prog 1",expected_result:"ok",
    editable_paths:["src/"],target:"cpu",duration_minutes:60,model:"gpt-6-luna",reasoning_effort:"max",statement:"",
    target_description:"",execution_validation:null,holdout_benchmark_command:"./prog 2",tuned_build_command:"make CFLAGS=-O3"};
  const project={name:"P",state:"ready",ready:true,missing:[],contract};
  const page=prepareView(project,{});
  assert(page.includes('name="holdout_benchmark_command" value="./prog 2"'));
  assert(page.includes('<textarea name="tuned_build_command" rows="2"')&&page.includes(">make CFLAGS=-O3</textarea>"));
  const {holdout_benchmark_command,tuned_build_command,...legacy}=contract;
  const before=prepareView({...project,contract:legacy},{});
  assert(before.includes('name="holdout_benchmark_command" value=""')&&before.includes('name="seed" value="23"'));
});

test("A first user sees why a launch is disabled and finds the expert settings folded",()=>{
  const contract={model:"gpt-6-luna",reasoning_effort:"max",generator_pool:[]};
  const mission={id:"one",name:"Fixture",project_id:"project",target:"cpu",contract:{...contract,contract}};
  const offline=preparedView(mission,{submission_enabled:false,submission_message:"Créez le fichier romeo.json",connection:{targets:[]}});
  assert(offline.includes('data-action="launch" disabled'));
  assert(offline.includes("ce poste n’est pas relié à ROMEO")&&offline.includes("Créez le fichier romeo.json"));
  assert(!offline.includes("Vous pouvez maintenant lancer"));
  const ready=preparedView(mission,{submission_enabled:true,connection:{targets:["cpu"]}});
  assert(!ready.includes("Lancement impossible")&&ready.includes("Vous pouvez maintenant lancer"));
  const base={build_command:"make",test_command:"",benchmark_command:"",expected_result:"",editable_paths:["a.c"],
    target:"cpu",duration_minutes:60,model:"gpt-6-luna",reasoning_effort:"max",statement:"",target_description:"",
    execution_validation:null,search:{algorithm:"ab-mcts-a",distribution:"gaussian"},seed:23,search_remeasure:3};
  const project=contract=>({name:"P",state:"needs_input",ready:false,missing:[],contract});
  assert(String(prepareView(project(base),{})).includes('<details class="advanced-settings"><summary>'));
  for(const changed of [{seed:29},{holdout_benchmark_command:"./prog 2"},{search:{algorithm:"standard-mcts"}}])
    assert(String(prepareView(project({...base,...changed}),{})).includes('<details class="advanced-settings" open>'));
});

test("A cut output comparison is announced, and the time-lines box fills the pattern",()=>{
  const campaign={id:"a",name:"case",state:"unconfirmed",trial_count:0,trees:[],integrations:[],
    analyses:[],decisions:[],downloads:{code:false,report:false,csv:true}};
  for(const view of [missionView,resultsView]) {
    assert(view({...campaign,output_check:"reference_unstable"}).includes("Comparaison des résultats désactivée"));
    assert(!view({...campaign,output_check:"reference"}).includes("Comparaison des résultats désactivée"));
  }
  const info={time_lines_pattern:"(?i)temps"};
  const base={build_command:"make",test_command:"",benchmark_command:"",expected_result:"",editable_paths:["a.c"],
    target:"cpu",duration_minutes:60,model:"gpt-6-luna",reasoning_effort:"max",statement:"",target_description:"",
    execution_validation:null,search:{algorithm:"ab-mcts-a",distribution:"gaussian"},seed:23,search_remeasure:3};
  const page=contract=>String(prepareView({name:"P",state:"needs_input",ready:false,missing:[],contract},info));
  assert(page(base).includes('name="output_ignore_times" data-pattern="(?i)temps" >'));
  const ticked=page({...base,output_ignore_pattern:"(?i)temps"});
  assert(ticked.includes('data-pattern="(?i)temps" checked>')&&!ticked.includes("advanced-settings\" open"));
  assert(page({...base,output_ignore_pattern:"^debug"}).includes('<details class="advanced-settings" open>'));
});

test("The connection assistant asks for the ROMEO login and shows each check to fix",()=>{
  const info={submission_enabled:false,submission_message:"Connexion à ROMEO absente",models:[]};
  const connection={path:"/data/romeo.json",exists:false,connector_problem:null,default_codex_config:"/home/u/.codex/config.toml",
    templates:{base_dir:"/scratch_p/{login}/forest-app"},values:{login:"",codex_config:"/home/u/.codex/config.toml",base_dir:"",
    spack_packages:["/fmrcj5jrubquulzxeqmhucxqunhodrxp"]}};
  const fresh=String(settingsView(info,0,connection));
  assert.match(fresh,/Identifiant ROMEO<input name="login" value="" required/);
  assert.match(fresh,/name="base_dir" value="" autocomplete="off" spellcheck="false" data-template="\/scratch_p\/\{login\}\/forest-app"/);
  assert.match(fresh,/<details class="advanced-settings"><summary><strong>Chemins sur ROMEO/);
  assert.match(fresh,/data-action="test-connection" disabled/, "Nothing to test before the first save");
  assert.doesNotMatch(fresh,/connection-checks/);
  const tested=String(settingsView(info,0,{...connection,exists:true},{ok:false,checks:[
    {label:"Compte ROMEO",ok:true,detail:""},{label:"Python de Forest",ok:false,detail:"introuvable"}],
    suggestions:{dsh_base_url:"http://romeo1.univ-reims.fr:11354/v1"}}));
  assert.doesNotMatch(tested,/data-action="test-connection" disabled/);
  assert.match(tested,/OK<\/span><div><strong>Compte ROMEO/);
  assert.match(tested,/À corriger<\/span><div><strong>Python de Forest<\/strong><small>introuvable/);
  assert.match(tested,/Valeurs observées sur ROMEO : http:\/\/romeo1.univ-reims.fr:11354\/v1/);
  assert.match(tested,/data-action="apply-connection-suggestions"/);
  assert.equal(String(settingsView(info,0)).includes("connection-form"),false);
});
