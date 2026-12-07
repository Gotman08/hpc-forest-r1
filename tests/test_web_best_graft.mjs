import test from "node:test";
import assert from "node:assert/strict";
import {prepareView,preparedView} from "../src/hpc_forest/webapp/static/views.mjs";
import {searchFormValues} from "../src/hpc_forest/webapp/static/search.mjs";
import {validationFormValues} from "../src/hpc_forest/webapp/static/validation.mjs";

const contract=(over={})=>({build_command:"make",test_command:"make test",benchmark_command:"./run",
  expected_result:"Sortie exacte",editable_paths:["src/"],target:"cpu",duration_minutes:60,model:"gpt-6-luna",
  reasoning_effort:"max",statement:"",target_description:"",execution_validation:null,
  search:{algorithm:"ab-mcts-a",distribution:"gaussian"},generator_pool:[],evolution:{enabled:false},...over});
const project=c=>({id:"p",name:"Projet",state:"ready",ready:true,missing:[],contract:c});
const mission=c=>({id:"m",name:"Projet",project_id:"p",target:"cpu",created:1793178000,
  contract:{model:c.model,reasoning_effort:c.reasoning_effort,contract:c}});
const unescape=text=>text.replace(/&lt;/g,"<").replace(/&gt;/g,">").replace(/&quot;/g,'"').replace(/&#39;/g,"'").replace(/&amp;/g,"&");
// What new FormData(form) reads from the rendered form's final assembly choice.
const chosen=page=>{
  const control=String(page).match(/<select name="forest_integration">(.*?)<\/select>/s);
  const option=control&&control[1].match(/<option value="([^"]*)" selected/);
  return option?{forest_integration:unescape(option[1])}:{};
};
// The transformation formContract() in app.mjs applies before its PUT of the whole contract.
const saved=page=>validationFormValues(searchFormValues({model:"gpt-6-luna",reasoning_effort:"max",...chosen(page)}));

test("The form offers the final assembly and saves the chosen one",()=>{
  assert.equal(saved(prepareView(project(contract({forest_integration:"best-graft-v1"})))).forest_integration,"best-graft-v1");
  // The default choice sends the application default, which the server stores as an absent field.
  const page=String(prepareView(project(contract())));
  assert.equal(saved(page).forest_integration,"memory-guided-v1");
  assert.match(page,/<option value="best-graft-v1" >Greffes remesurées sur le meilleur programme<\/option>/);
  assert.equal((page.match(/name="forest_integration"/g)||[]).length,1);
});

test("The prepared mission names a non-default final integration",()=>{
  const c=contract({forest_integration:"best-graft-v1"});
  assert.match(String(preparedView(mission(c))),/<br>Intégration finale : best-graft-v1<\/p>/);
  assert(!String(preparedView(mission(contract()))).includes("Intégration finale"));
});

test("The field stays data in both views",()=>{
  const hostile=`<x-evil data-x="1">&'`, c=contract({forest_integration:hostile});
  for(const page of [String(prepareView(project(c))),String(preparedView(mission(c)))]) {
    assert.doesNotMatch(page,/<x-evil/i);
  }
  assert(String(preparedView(mission(c))).includes("&lt;x-evil"));
  // An unknown value is no choice of the form: saving falls back to the default.
  assert.equal(saved(prepareView(project(c))).forest_integration,"memory-guided-v1");
});
