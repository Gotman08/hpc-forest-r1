// View corpus for the escaping tests: corpus(text,{ids,empty}) -> [[name, m => view, hasText]],
// with m = {helpers, icons, views, graph, search, validation, models, charts, report} (module namespaces).
// text fills every display field; ids:true also puts it into identifiers and server counts.
// The name before ":" is the function that produced the view.
export const BENIGN = "Projet A";
export const HOSTILE = `<x-evil data-x="1">&'`;

const time = 1793178000;
// Markup arguments (empty-state actions) are trusted when the helpers can say so.
const raw = (m, value) => m.helpers.trusted ? m.helpers.trusted(value) : value;

export function corpus(t, {ids=false, empty=false}={}) {
  const id = key => ids ? t + key : "c0ffee" + key, n = value => ids ? t : value;
  const catalog = [
    {id:"gpt-6-luna", label:t, efforts:["max", t], provider:"openai", default_effort:"max"},
    {id:"dsh-x", label:t + " ROMEO", efforts:["none", "high"], provider:"dsh-romeo", default_effort:"high"},
    {id:t, label:t, efforts:["low", "max"]},
    {id:"tiny", label:"Tiny", efforts:["low", "high"]},
  ];
  const required = {nodes:1, sockets_per_node:2, cpus_per_task:64, threads_per_core:1, required_threads:32,
    parallelism:"gnu_openmp_required", omp_proc_bind:t, omp_places:"cores", omp_wait_policy:"active",
    min_work_cpu_ns:5000, min_parallel_cpu_ratio:1.5, mem_gb:t, cpu_vendor:t, cpu_architecture:t,
    gcc_version:t};
  const evidence = {parallelism:{status:"passed", limitations:t,
    regions:[{passed:false, active_threads:1, distinct_cpus:1}, {passed:true, active_threads:32, distinct_cpus:t}]}};
  const allocation = {status:"passed", required, allowed_cpus:[0, 1, 2, 3], physical_cores:4, sockets:[0],
    cpu:{architecture:t, vendor:t, model:t}};
  const contract = (over={}) => ({build_command:t, test_command:t + "\nmake test", benchmark_command:t,
    expected_result:t, editable_paths:[t, "src/kernel.c"], target:"cpu", duration_minutes:60, model:"gpt-6-luna",
    reasoning_effort:"max", statement:t, target_description:t, execution_validation:null,
    search:{algorithm:"ab-mcts-a", distribution:"gaussian"}, generator_pool:[], evolution:{enabled:false},
    seed:n(29), search_remeasure:n(5), holdout_benchmark_command:t, tuned_build_command:t, ...over});
  const node = (key, over={}) => ({id:id(key), trial_id:id("t" + key), parent:null, state:"valid", correct:true,
    seconds:.05, ...over});
  const trees = () => [
    {id:t, subject:t, correct_count:n(2), nodes:[
      node("a", {role:t}),
      node("b", {parent:id("a"), seconds:.000004}),
      node("c", {parent:id("ta"), state:"incorrect", correct:false, seconds:null}),
      node("d", {parent:id("b"), state:"pending", correct:null, seconds:null}),
      node("e", {parent:id("b"), state:"generating", correct:null, seconds:12.5}),
      node("f", {parent:id("x9"), state:"infrastructure_error", correct:null, seconds:null}),
    ]},
    {id:t + "2", subject:t, correct_count:n(1), nodes:[
      node("g", {parent:id("a"), state:"running", correct:null, seconds:null}),
      node("h", {parent:id("g1"), state:"reserved", correct:null, seconds:null}),
      node("i", {parent:id("h"), seconds:3}),
    ]},
    {id:t + "3", subject:t, correct_count:n(0), nodes:[node("j", {parent:id("k")}), node("k", {parent:id("j")})]},
  ];
  const integrations = () => [{id:id("g1"), role:t, state:"valid", correct:true, seconds:.5, sources:[id("a")]}];
  const diagnostics = () => ({policy:t, trees:[{root_trials:n(1), refinements:n(2), max_depth:n(3)}, {max_depth:1}],
    models:[{model:t, effort:t, admitted:n(2), correct:n(1), unscored:n(1), best_seconds:.2},
      {model:t, admitted:n(4), correct:n(0), unscored:n(4), best_seconds:null}]});
  // The server sends the end report as display text; "later" stands for a block kind this page does not know.
  const finalReport = (over={}) => ({schema:"hpc-forest-final-report-v1", title:t, name:t, state:"confirmed",
    verdict:t, summary:t, sections:[
      {title:t, wide:false, blocks:[{kind:"fields", rows:[{label:t, value:t, code:false},
        {label:t + " 2", value:t, code:true}]}, {kind:"note", text:t}]},
      {title:t + " 2", wide:false, blocks:[{kind:"list", title:t, items:[t, t + " 2"]},
        {kind:"list", title:"", items:[t]}, {kind:"quote", title:t, text:t}, {kind:"quote", title:"", text:t},
        {kind:"later", text:t}]},
      {title:t + " 3", wide:true, blocks:[{kind:"table", columns:[t, t + " 2"], numeric:[1],
        rows:[[t, n("12")], [t, "—"]]}, {kind:"table", columns:[t], rows:[]}]},
    ], ...over});
  const campaign = (over={}) => ({id:id("c1"), name:t, state:"running", trial_count:n(9), host:t, started:time,
    mission_id:id("m1"), truncated:false, trees:trees(), integrations:integrations(), execution_validation:{required,
      allocation, evidence}, best_confirmed:null, final_g_status:t, search_diagnostics:diagnostics(),
    advisor:{enabled:true, scope:"treequest_parent_proposals", calls:2, reorders:1, seconds:1.2, last_status:t},
    analyses:[{role:t, created:time}], decisions:[], events:[{kind:t, created:time}], closure_history:[],
    search_stop_reason:null, model:t, effort:t, machine:t, compiler:t, confirmation_repetitions:t, protocol_id:t,
    reference_seconds:.2, seconds:.1, speedup:2, downloads:{code:true, report:true, csv:true},
    final_report:finalReport(), ...over});
  const trial = (over={}) => ({id:id("a"), state:"valid", correct:true, reason:t, phase:t, commit:t,
    files:[t + ".c", "src/b.c"], seconds:.05, times:[.05, .049], evaluations:[{note:t}], hypothesis:t,
    execution_validation:{allocation, parallelism:evidence.parallelism}, generator:{model:t, reasoning_effort:t},
    parent:id("p"), delegation_parent:t, base_source_id:id("b"), base_commit:t, transformations:[t], sources:[id("s")],
    advice_ids:[], control_decision_id:null, ...over});
  const project = (over={}) => ({id:id("p1"), name:t, state:"ready", ready:true, missing:[],
    files:[{path:t + "/main.c", bytes:120}, {path:"src/b.c", bytes:5_000_000}], total_bytes:5_000_120,
    ignored_files:n(3), attachments:[{name:t, bytes:2048}], model:"gpt-6-luna", effort:t, contract:contract(), ...over});
  const uploads = count => Array.from({length:count}, (_, i) => i % 2 ? {name:t + i, size:i * 900}
    : {relativePath:t + "/f" + i + ".c", name:"f" + i + ".c", size:i});
  const info = (over={}) => ({models:catalog, submission_enabled:true, submission_message:t,
    connection:{targets:["cpu", "gpu"], dsh_romeo_configured:true, search_algorithms:{cpu:["ab-mcts-m"]}}, ...over});
  const prepared = (over={}) => ({id:id("m1"), name:t, project_id:id("p1"), target:"cpu", created:time,
    contract:{model:"dsh-x", reasoning_effort:"high", contract:contract({model:"dsh-x", execution_validation:required,
      search:{algorithm:t, distribution:t}, generator_pool:[{model:"gpt-6-luna", reasoning_effort:t}],
      evolution:{enabled:true}})}, ...over});
  const mission = (over={}) => ({id:id("m1"), name:t, state:"running", job_id:t, model:"gpt-6-luna", effort:t,
    progress:{host:t}, synced_at:time, campaign_id:id("c1"), execution_validation:required, ...over});
  const kinds = ["project", "prepared", "mission", "campaign"];
  const records = count => Array.from({length:count}, (_, i) => ({id:id("r" + i), kind:kinds[i % 4],
    name:t + " " + i, state:["needs_input", "prepared", "running", "confirmed"][i % 4], speedup:i % 3 ? 1.5 : null,
    created:time, started:i % 2 ? time : undefined, host:i % 8 === 3 ? t : undefined, job_id:i % 8 === 2 ? t : undefined}));
  const pages = ["project", "prepare", "mission", "results", "history", "settings"];
  const cases = [
    ...pages.map(page => ["shell:" + page, m => m.views.shell(page, t), true]),
    ["shell:anonymous", m => m.views.shell("project"), false],
    ["projectView:new", m => m.views.projectView(null), false],
    ["projectView:uploads", m => m.views.projectView(null, uploads(3), [{id:id("p2"), name:t}]), true],
    ["projectView:many-uploads", m => m.views.projectView(null, uploads(14)), true],
    ["projectView:imported", m => m.views.projectView(project(),
      [], [{id:id("p0"), name:t}, {id:id("p1"), name:t + " 1"}]), true],
    ["projectView:plain", m => m.views.projectView(project({attachments:[], ignored_files:0, model:t, effort:"max",
      files:[{name:t, size:10}, {path:"src/c.c"}]})), true],
    ["prepareView:migration", m => m.views.prepareView(project({missing:[{field:"migration", label:t}],
      ready:false})), true],
    ["prepareView:ready", m => m.views.prepareView(project({contract:contract({target:"gpu",
      execution_validation:required, search:{algorithm:"ab-mcts-m"}, generator_pool:[{model:"dsh-x",
        reasoning_effort:"high"}], evolution:{enabled:true}})}), info()), true],
    ["prepareView:missing", m => m.views.prepareView(project({state:"needs_input", ready:false,
      missing:[{field:"a", label:t}, {field:"b", label:t + " 2"}], contract:contract({duration_minutes:t})}),
    {connection:{targets:["cpu"]}}), true],
    ["preparedView:dsh", m => m.views.preparedView(prepared(), info({connection:{targets:["cpu"]}})), true],
    ["preparedView:dsh-configured", m => m.views.preparedView(prepared(), info()), true],
    ["preparedView:plain", m => m.views.preparedView(prepared({target:t, contract:{model:"gpt-6-luna",
      reasoning_effort:"max"}}), {}), true],
    ["missionView:running", m => m.views.missionView(campaign({truncated:true}), id("b")), true],
    ["missionView:confirmed", m => m.views.missionView(campaign({state:"confirmed", mission_id:undefined,
      host:undefined, target:t, best_confirmed:{is_baseline:false}, analyses:[{}, {}], decisions:[{}, {}],
      search_stop_reason:"budget_exhausted", model:undefined, backend:t, effort:undefined})), true],
    ["missionView:no-gain", m => m.views.missionView(campaign({state:"no_gain", trial_count:n(0), analyses:[],
      decisions:[{}], search_stop_reason:t, final_g_status:undefined, model:undefined, backend:undefined,
      search_diagnostics:undefined, integrations:undefined, host:undefined, target:undefined})), true],
    ["missionView:empty", m => m.views.missionView(campaign({trees:[], integrations:[]}), null, false), true],
    ...["code", "diff", "tests", "measures", "analysis"].map(tab =>
      ["trialPane:" + tab, m => m.views.trialPane(trial(), {path:"src/b.c", content:t, diff:t}, tab), true]),
    ["trialPane:loading", m => m.views.trialPane(trial(), null, "code"), true],
    ["trialPane:diff-unavailable", m => m.views.trialPane(trial(), {path:t + ".c", diff_available:false}, "diff"),
      true],
    ["trialPane:diff-truncated", m => m.views.trialPane(trial(), {path:t + ".c", diff:t, diff_truncated:true},
      "diff"), true],
    ["trialPane:diff-same", m => m.views.trialPane(trial(), {path:t + ".c", diff:""}, "diff"), true],
    ["trialPane:no-files", m => m.views.trialPane(trial({files:[], generator:null}), null, "code"), false],
    ["trialPane:incorrect", m => m.views.trialPane(trial({state:"incorrect", correct:false, reason:null,
      evaluations:[], execution_validation:null}), null, "tests"), true],
    ["trialPane:unscored", m => m.views.trialPane(trial({state:"pending", correct:null, commit:null,
      generator:{}}), null, "tests"), true],
    ["trialPane:no-measures", m => m.views.trialPane(trial({times:[], seconds:null}), null, "measures"), true],
    ["trialPane:no-hypothesis", m => m.views.trialPane(trial({hypothesis:""}), null, "analysis"), true],
    ["resultsView:confirmed", m => m.views.resultsView(campaign({state:"confirmed",
      best_confirmed:{is_baseline:false}})), true],
    ["resultsView:baseline", m => m.views.resultsView(campaign({state:"confirmed", best_confirmed:{is_baseline:true},
      seconds:.2, downloads:{code:true, report:false, csv:false}})), true],
    ["resultsView:no-gain", m => m.views.resultsView(campaign({state:"no_gain", best_confirmed:{}, seconds:.3,
      speedup:.6, trial_count:n(40), host:undefined, machine:undefined, compiler:undefined,
      confirmation_repetitions:undefined, protocol_id:undefined, execution_validation:undefined})), true],
    ["resultsView:unconfirmed", m => m.views.resultsView(campaign({state:"unconfirmed", trees:[], integrations:[],
      downloads:{code:false, report:false, csv:true}, final_report:finalReport({state:"unconfirmed"})})), true],
    ["resultsView:no-report", m => m.views.resultsView(campaign({state:"confirmed", best_confirmed:{},
      final_report:undefined})), true],
    ["historyView:rows", m => m.views.historyView(records(8), "", t), true],
    ["historyView:first-page", m => m.views.historyView(records(53), "", "", 1, 25), true],
    ["historyView:middle-page", m => m.views.historyView(records(53), "", "", 3), true],
    ["historyView:last-page", m => m.views.historyView(records(53), "", "", 6), true],
    ["historyView:filtered", m => m.views.historyView(records(4), "confirmed", t + " 3"), true],
    ["historyView:no-match", m => m.views.historyView(records(4), "failed", t), true],
    ["historyView:empty", m => m.views.historyView([]), false],
    ["historyView:unnamed", m => m.views.historyView([{id:id("r"), kind:"project", state:"needs_input"}], "", "",
      NaN, 7), false],
    ["settingsView:configured", m => m.views.settingsView(info({connection:{targets:["cpu", t],
      dsh_romeo_configured:true}}), n(3)), true],
    ["settingsView:bare", m => m.views.settingsView({submission_enabled:false, submission_message:t}, n(0)), true],
    ["remoteMissionView:running", m => m.views.remoteMissionView(mission(), campaign()), true],
    ["remoteMissionView:failed", m => m.views.remoteMissionView(mission({state:"failed", last_error:t,
      sync_error:true}), campaign()), true],
    ["remoteMissionView:recovery", m => m.views.remoteMissionView(mission({state:"recovery_required",
      campaign_id:null}), null), true],
    ["remoteMissionView:stopping", m => m.views.remoteMissionView(mission({stop_requested_at:time}), campaign()), true],
    ["remoteMissionView:queued", m => m.views.remoteMissionView(mission({state:"queued", job_id:null, progress:null,
      campaign_id:null, execution_validation:null, model:"retired-model"}), null), true],
    ["remoteMissionView:completed", m => m.views.remoteMissionView(mission({state:"completed"}),
      campaign({state:"confirmed"})), true],
    ["eventsView:events", m => m.views.eventsView({closure_history:[{kind:t, created:time}],
      decisions:[{action:t, created_at:time}], events:[{role:t}, {}]}), true],
    ["eventsView:analyses", m => m.views.eventsView({analyses:[{role:t, summary:t, created:time}]}, true), true],
    ["eventsView:none", m => m.views.eventsView({decisions:[], events:[]}), false],
    ["forestMarkup:empty", m => m.graph.forestMarkup({trees:[]}), false],
    ["forestMarkup:active", m => m.graph.forestMarkup(campaign(), id("d")), true],
    ["forestMarkup:stopped", m => m.graph.forestMarkup(campaign({state:"failed", integrations:undefined})), true],
    ["forestMarkup:sparse", m => m.graph.forestMarkup({trees:[{id:t, subject:t, correct_count:n(1),
      nodes:[node("z", {parent:id("g2")})]}, {id:t + "0", subject:t, correct_count:n(0), nodes:[]}],
    integrations:[{id:id("g2"), seconds:1}]}), true],
    ["searchControls:pool", m => m.search.searchControls(contract({model:"dsh-x", search:{algorithm:"ab-mcts-m"},
      generator_pool:[{model:"gpt-6-luna", reasoning_effort:t}], evolution:{enabled:true}}), info()), true],
    ["searchControls:default", m => m.search.searchControls({target:"gpu"}, {}), false],
    ["searchSummary:none", m => m.search.searchSummary({}), false],
    ["searchSummary:advisor", m => m.search.searchSummary(campaign()), true],
    ["searchSummary:priorities", m => m.search.searchSummary(campaign({advisor:{enabled:true, scope:"queue"}})), true],
    ["searchSummary:plain", m => m.search.searchSummary(campaign({advisor:{enabled:false}})), true],
    ["searchSummary:no-trees", m => m.search.searchSummary({search_diagnostics:{policy:t, models:[]}}), true],
    ["modelFields:dsh", m => m.models.modelFields(contract({model:"dsh-x", reasoning_effort:"none"}),
      info({connection:{}})), true],
    ["modelFields:configured", m => m.models.modelFields(contract({model:"dsh-x"}), info()), true],
    ["modelFields:fallback", m => m.models.modelFields({model:t, reasoning_effort:t}, {}), false],
    ["modelFields:first-effort", m => m.models.modelFields({model:"tiny", reasoning_effort:"max"}, info()), true],
    ["validationControls:off", m => m.validation.validationControls({}), false],
    ["validationControls:on", m => m.validation.validationControls({execution_validation:{...required,
      sockets_per_node:t, omp_proc_bind:"spread", omp_places:"threads", omp_wait_policy:"passive"}}), true],
    ["validationControls:defaults", m => m.validation.validationControls({execution_validation:{}}), false],
    ["validationSummary:empty", m => m.validation.validationSummary(), false],
    ["validationSummary:null", m => m.validation.validationSummary(null, t), true],
    ["validationSummary:passed", m => m.validation.validationSummary({required, allocation, evidence}, t), true],
    ["validationSummary:failed", m => m.validation.validationSummary({required:{...required,
      parallelism:"not_required", sockets_per_node:null}, allocation:{status:"failed"},
      winner:{parallelism:{status:"failed", regions:[{passed:false, active_threads:t, distinct_cpus:1}]}}}), true],
    ["validationSummary:reference", m => m.validation.validationSummary({winner:{parallelism:{status:"reference_only"}}}),
      false],
    ["validationSummary:unknown", m => m.validation.validationSummary({evidence:{parallelism:{status:t}}}), true],
    ["validationSummary:pending", m => m.validation.validationSummary({required}), true],
    ["timeComparison:faster", m => m.charts.timeComparison(campaign({best_confirmed:{}})), false],
    ["timeComparison:slower", m => m.charts.timeComparison(campaign({best_confirmed:{}, seconds:.3})), false],
    ["timeComparison:same", m => m.charts.timeComparison(campaign({best_confirmed:{}, seconds:.2})), false],
    ["timeComparison:baseline", m => m.charts.timeComparison(campaign({best_confirmed:{is_baseline:true}})), false],
    ["timeComparison:unavailable", m => m.charts.timeComparison(campaign()), false],
    ["outcomeChart:preview", m => m.charts.outcomeChart({trial_count:40, trees:trees(), integrations:integrations()}),
      false],
    ["outcomeChart:complete", m => m.charts.outcomeChart({trees:[{nodes:[{id:"a", correct:true}]}]}), false],
    ["outcomeChart:empty", m => m.charts.outcomeChart({}), false],
    ["outcomeChart:no-nodes", m => m.charts.outcomeChart({trees:[{}], integrations:integrations()}), false],
    ["finalReport:blocks", m => m.report.finalReport(finalReport()), true],
    ["finalReport:unknown-state", m => m.report.finalReport(finalReport({state:t, sections:[]})), true],
    ["finalReport:absent", m => m.report.finalReport(null), false],
    ["badge:label", m => m.helpers.badge("valid", t), true],
    ["badge:unknown", m => m.helpers.badge(t), true],
    ["badge:none", m => m.helpers.badge(), false],
    ["safeJSON", m => m.helpers.safeJSON({text:t}), true],
    ["icon", m => m.icons.icon("missing"), false],
  ];
  if(empty) cases.push(["empty", m => m.views.empty(t, t, raw(m, '<a class="button primary" href="#/project/new">'+
    "Déposer un projet</a>")), true]);
  // The module-level model catalog changes labels, so every case sets it first.
  return cases.map(([name, view, hasText]) => [name, m => (m.models.setModelCatalog(catalog), view(m)), hasText]);
}
