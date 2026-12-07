import test from "node:test";
import assert from "node:assert/strict";
import {preparedView, prepareView, SHORT_DURATION_MINUTES} from "../src/hpc_forest/webapp/static/views.mjs";

const WARNING=/Durée courte pour une recherche réelle/;
const contract={model:"dsh-deepseek-v4.1-flash-1017-1m",reasoning_effort:"max",build_command:"make",test_command:"make test",
  benchmark_command:"./run",expected_result:"ok",editable_paths:["src"],target:"cpu",statement:"",
  search:{algorithm:"ab-mcts-a",distribution:"gaussian"},generator_pool:[],evolution:{enabled:false}};
const prepared=duration=>String(preparedView({id:"one",name:"Fixture",project_id:"project",target:"cpu",
  contract:{...contract,contract:{...contract,duration_minutes:duration}}}));

test("the prepared mission warns before launch when its duration is short",()=>{
  assert.equal(SHORT_DURATION_MINUTES,30);
  for(const minutes of [1,20,29,"29",29.5]) assert.match(prepared(minutes),WARNING,String(minutes));
});

test("usable or unreadable durations do not warn",()=>{
  for(const minutes of [30,"30",60,1440,0,-5,"",null,undefined,"abc","<x-evil>"])
    assert.doesNotMatch(prepared(minutes),WARNING,String(minutes));
});

test("the contract form warns under the saved duration",()=>{
  const project=duration=>({id:"p",name:"Fixture",state:"ready",ready:true,missing:[],
    contract:{...contract,duration_minutes:duration}});
  assert.match(String(prepareView(project(15),{})),WARNING);
  assert.doesNotMatch(String(prepareView(project(45),{})),WARNING);
});
