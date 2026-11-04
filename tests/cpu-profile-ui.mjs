import test from "node:test";
import assert from "node:assert/strict";
import {validationControls, validationFormValues, validationSummary} from "../src/hpc_forest/webapp/static/validation.mjs";
import {preparedView} from "../src/hpc_forest/webapp/static/views.mjs";

test("prepared target description is reviewable and escaped",()=>{
  const contract={model:"dsh-deepseek-v4.1-flash-1017-1m",reasoning_effort:"max",
    target_description:"EPYC 7713 <target>, 256 threads; measurements on EPYC 9654"};
  const html=String(preparedView({id:"one",name:"Fixture",project_id:"project",target:"cpu",
    contract:{...contract,contract}}));
  assert.match(html,/Matériel cible transmis aux agents/);
  assert.match(html,/EPYC 7713 &lt;target&gt;, 256 threads/);
  assert(!html.includes("<target>"));
});

test("CPU profile constraints survive editing and appear before launch",()=>{
  const values=validationFormValues({validation_enabled:"yes",validation_nodes:"1",
    validation_cpus_per_task:"64",validation_mem_gb:"32",validation_cpu_vendor:"AuthenticAMD",
    validation_cpu_architecture:"x86_64",validation_gcc_version:"14.2.0",validation_sockets_per_node:""});
  assert.equal(values.execution_validation.mem_gb,32);
  assert.equal(values.execution_validation.cpu_vendor,"AuthenticAMD");
  assert.equal(values.execution_validation.gcc_version,"14.2.0");
  assert.equal(values.execution_validation.sockets_per_node,null);
  const html=validationControls(values);
  assert.match(html,/name="validation_mem_gb" value="32"/);
  const summary=validationSummary({required:values.execution_validation,
    allocation:{cpu:{model:"Actual <CPU>"},status:"passed",allowed_cpus:[0],physical_cores:1,sockets:[0]}});
  assert.match(summary,/32 Gio/);
  // The recorded-evidence JSON also contains the escaped model: check the row itself.
  assert.match(summary,/<div><dt>CPU observé<\/dt><dd>Actual &lt;CPU&gt;<\/dd><\/div>/);
  assert(!summary.includes("<CPU>"));
});

test("blank optional hardware fields do not rewrite historical contracts",()=>{
  const values=validationFormValues({validation_enabled:"yes",validation_cpus_per_task:"4",
    validation_mem_gb:"",validation_cpu_vendor:"",validation_cpu_architecture:"",validation_gcc_version:""});
  assert.deepEqual(values.execution_validation,{cpus_per_task:4});
});
