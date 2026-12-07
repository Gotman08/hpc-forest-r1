import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync, readdirSync} from "node:fs";
import {BENIGN, HOSTILE, corpus} from "./fixtures/web_views.mjs";
import * as helpers from "../src/hpc_forest/webapp/static/helpers.mjs";
import * as icons from "../src/hpc_forest/webapp/static/icons.mjs";
import * as views from "../src/hpc_forest/webapp/static/views.mjs";
import * as graph from "../src/hpc_forest/webapp/static/graph.mjs";
import * as search from "../src/hpc_forest/webapp/static/search.mjs";
import * as validation from "../src/hpc_forest/webapp/static/validation.mjs";
import * as models from "../src/hpc_forest/webapp/static/models.mjs";
import * as charts from "../src/hpc_forest/webapp/static/result-charts.mjs";
import * as report from "../src/hpc_forest/webapp/static/final-report.mjs";

const m = {helpers, icons, views, graph, search, validation, models, charts, report};
const {html, trusted, render, Markup} = helpers;
// These return primitive strings because tests read them with assert.match; callers trust them.
const PRIMITIVE = new Set(["validationSummary", "validationControls", "remoteMissionView"]);
const output = (name, view) => render({innerHTML:""}, PRIMITIVE.has(name.split(":")[0]) ? trusted(view) : view).innerHTML;
const rendered = (text, options) => corpus(text, options).map(([name, view, hasText]) =>
  [name, output(name, view(m)), hasText]);
// Escaping protects text and double-quoted attribute values only. Each attribute name in a start tag
// has no value or a double-quoted one: an unquoted value or an interpolated name lets text add attributes.
const startTag = /^<[a-zA-Z][\w-]*(?:\s+[\w:-]+(?:="[^"]*")?)*\s*\/?>$/;
const checkStartTags = (name, page) => {
  for (const tag of page.match(/<[a-zA-Z](?:[^>"]|"[^"]*")*>/g) ?? []) assert.match(tag, startTag, name + " " + tag);
};

test("Hostile text is escaped exactly once in every view, identifiers and counts included", () => {
  for (const options of [{}, {ids:true, empty:true}]) {
    for (const [name, page, hasText] of rendered(HOSTILE, options)) {
      assert.doesNotMatch(page, /<x-evil/i, name);
      assert(!page.includes('data-x="1"'), name);
      for (const twice of ["&amp;lt;", "&amp;quot;", "&amp;#39;", "&amp;amp;"]) assert(!page.includes(twice), name);
      if (hasText) assert(page.includes("&lt;x-evil"), name);
      checkStartTags(name, page);
    }
  }
  const results = new Map(rendered(HOSTILE, {ids:true}).map(([name, page]) => [name, page]));
  assert(results.get("resultsView:confirmed").includes('href="/api/campaigns/&lt;x-evil data-x=&quot;1&quot;&gt;&amp;&#39;c1/download/report"'));
  assert(results.get("historyView:rows").includes("&#39;r0\""));
});

test("Benign text leaves no escaped markup outside preformatted evidence", () => {
  for (const [name, page] of rendered(BENIGN, {empty:true})) {
    checkStartTags(name, page);
    // safeJSON is the escaped content of a <pre>, so its quotes are text.
    const text = name === "safeJSON" ? "" : page.replace(/<pre[^>]*>[\s\S]*?<\/pre>/g, "");
    for (const escaped of ["&lt;", "&gt;", "&quot;", "&#39;", "&amp;"]) assert(!text.includes(escaped), name);
  }
});

test("Attribute fragments and boolean ARIA values keep their markup", () => {
  const pages = new Map(rendered(BENIGN).map(([name, page]) => [name, page]));
  assert(pages.get("prepareView:missing").includes('rows="3" spellcheck="false" required'));
  assert(pages.get("prepareView:missing").includes('type="button" disabled'));
  assert(pages.get("prepareView:ready").includes('data-action="prepare" type="button">'));
  assert(pages.get("trialPane:tests").includes('aria-selected="false"'));
  assert(pages.get("trialPane:tests").includes('aria-selected="true"'));
  assert(pages.get("historyView:middle-page").includes('aria-label="Page 3" aria-current="page"'));
  assert(pages.get("historyView:first-page").includes('aria-label="Page précédente" disabled'));
  for (const [name, action] of [["projectView:new", "import"], ["preparedView:dsh", "launch"],
    ["remoteMissionView:stopping", "stop"]]) {
    assert(pages.get(name).includes(`data-action="${action}" disabled>`), name);
  }
});

test("Every view returns Markup except the three primitive strings, and every view is in the corpus", () => {
  const cases = corpus(BENIGN, {empty:true});
  for (const [name, view] of cases) {
    const value = view(m);
    if (PRIMITIVE.has(name.split(":")[0])) assert.equal(typeof value, "string", name);
    else assert(value instanceof Markup, name);
  }
  const covered = new Set(cases.map(([name]) => name.split(":")[0]));
  for (const [name, value] of Object.entries(views)) {
    if (typeof value === "function" && name !== "modelLabel") assert(covered.has(name), name);
  }
});

test("html`` escapes values once and keeps nested markup", () => {
  assert.equal(String(html`<b title="${`&<>"'`}">${"<i>"}</b>`), '<b title="&amp;&lt;&gt;&quot;&#39;">&lt;i&gt;</b>');
  assert.equal(String(html`<p>${html`<i>${"&"}</i>`}</p>`), "<p><i>&amp;</i></p>");
  assert.equal(String(html`<ul>${["<", html`<li>`, [html`<b>`, 1]]}</ul>`), "<ul>&lt;<li><b>1</ul>");
  assert.equal(String(html`${null}|${undefined}|${false}|${0}|${true}|${NaN}`), "|||0|true|NaN");
  assert(html`` instanceof Markup && html`` instanceof String && String(html``) === "");
  const markup = html`<b>`;
  assert.equal(trusted(markup), markup);
  assert.equal(String(trusted("<b>")), "<b>");
  assert.equal(String(trusted(null)), "");
  assert(helpers.badge("valid") instanceof Markup && helpers.safeJSON("<") instanceof Markup);
  assert.equal(String(helpers.safeJSON({a:"<"})), '{\n  &quot;a&quot;: &quot;&lt;&quot;\n}');
});

test("render() is the only sink and treats a primitive string as text", () => {
  const target = {innerHTML:"old"};
  assert.equal(render(target, html`<b>${"<"}</b>`), target);
  assert.equal(target.innerHTML, "<b>&lt;</b>");
  assert.equal(typeof target.innerHTML, "string");
  assert.equal(render(target, "<b>").innerHTML, "&lt;b&gt;");
  assert.equal(render(target, [html`<i>`, "&"]).innerHTML, "<i>&amp;");
  assert.equal(render(target, null).innerHTML, "");
});

// Source guard. Comments are ignored; the patterns are deliberately simple and fit these modules.
const STATIC = new URL("../src/hpc_forest/webapp/static/", import.meta.url);
const code = source => source.replace(/\/\*[\s\S]*?\*\//g, "").replace(/^\s*\/\/.*$/gm, "");
const sources = readdirSync(STATIC).filter(file => file.endsWith(".mjs"))
  .map(file => [file, code(readFileSync(new URL(file, STATIC), "utf8"))]);
const importedNames = source => [...source.matchAll(/import\s*\{([^}]*)\}\s*from/g)]
  .flatMap(match => match[1].split(",").map(item => item.trim().split(/\s+as\s+/).pop()).filter(Boolean));
const paramNames = list => list.split(",").map(item => item.replace(/[{}[\]\s.]/g, "").split(/[=:]/).pop());

// Problems that only show at run time in app.mjs, which node cannot import: an assignment or a local
// declaration that hits an imported binding (let html shadows html``), or the renamed route renderer.
function bindingProblems(source) {
  const found = [], names = importedNames(source), body = source.replace(/import\s*\{[^}]*\}\s*from[^;]*;/g, "");
  for (const name of names) {
    const n = name.replace(/\$/g, "\\$"), free = `(?<![\\w$.])${n}(?![\\w$])`;
    const patterns = {
      assigned: `${free}\\s*(?:[-+*/%&|^]|\\*\\*|<<|>>>?|&&|\\|\\||\\?\\?)?=(?![=>])`,
      incremented: `${free}\\s*(?:\\+\\+|--)|(?:\\+\\+|--)\\s*${free}`,
      declared: `\\b(?:let|const|var|function|class)\\s+${free}|\\b(?:let|const|var)\\s+[\\w$]+(?:\\s*,\\s*[\\w$]+)*\\s*,\\s*${free}`,
      parameter: `${free}\\s*=>|catch\\s*\\(\\s*${free}\\s*\\)`,
    };
    for (const [kind, pattern] of Object.entries(patterns)) if (new RegExp(pattern).test(body)) found.push(kind + " " + name);
    for (const match of body.matchAll(/\(([^()]*)\)\s*=>|function\s*[\w$]*\s*\(([^()]*)\)|(?:let|const|var)\s*[{[]([^}\]]*)[}\]]\s*=/g)) {
      if (paramNames(match[1] ?? match[2] ?? match[3]).includes(name)) found.push("shadowed " + name);
    }
  }
  if (names.includes("render")) {
    if (/(?<![\w$.])render(?!\s*\()(?![\w$])/.test(body)) found.push("render used as a value");
    if (/(?<![\w$.])render\s*\(\s*\)/.test(body)) found.push("render() without a target");
  }
  if (/(?<![\w$.])e\(/.test(body)) found.push("leftover e()");
  return found;
}

test("The binding guard catches shadowed imports and the renamed renderer", () => {
  const head = 'import {html, render} from "./helpers.mjs";\n';
  for (const bad of ["let html,name=\"\";", "html=view;", "const f=(a,html)=>a;", "items.map(html=>html);",
    "function f(render) {}", "window.addEventListener(\"hashchange\",render);", "await render();", "e(text);"]) {
    assert.notDeepEqual(bindingProblems(head + bad), [], bad);
  }
  assert.deepEqual(bindingProblems(head + "render(main(),html`<b>${view}</b>`); const view=1;"), []);
});

test("Static modules keep one HTML sink and escape by default", () => {
  const trust = /trusted\((?!paths\[|validationSummary\(|validationControls\(|remoteMissionView\()/;
  const sink = /\b(?:innerHTML|outerHTML|insertAdjacentHTML|document\.write(?:ln)?|setHTMLUnsafe|parseHTMLUnsafe|DOMParser|srcdoc|createContextualFragment)\b/;
  for (const [file, source] of sources) {
    assert.deepEqual(bindingProblems(source), [], file);
    if (file !== "helpers.mjs") {
      assert.doesNotMatch(source, sink, file);
      assert.doesNotMatch(source, /\bescapeHTML\b/, file);
      // Only html`` and trusted() build Markup: a new Markup( elsewhere would be one more trust point.
      assert.doesNotMatch(source, /\bMarkup\b/, file);
      // Arrays of markup are interpolated directly; only html`` itself joins them.
      assert(!source.includes('.join("")'), file);
    }
    assert.doesNotMatch(source, trust, file);
    // An interpolated attribute value sits inside double quotes, where escaping protects it. The check
    // reads every template literal, URLs included: build a query string by concatenation instead.
    assert.doesNotMatch(source, /[\w-]=\$\{/, file);
    const markup = file === "icons.mjs" ? source.replace(/const paths = \{[\s\S]*?\n\};/, "") : source;
    assert.doesNotMatch(markup, /["']<[a-z!/]/i, file);
  }
});

test("Both themes define the same color tokens and every var() is defined", () => {
  const css = readFileSync(new URL("styles.css", STATIC), "utf8").replace(/\r\n/g, "\n");
  const tokens = selector => Object.fromEntries([...css.slice(css.indexOf(selector + " {")).match(/\{([^}]*)\}/)[1]
    .matchAll(/(--[\w-]+):\s*([^;]+);/g)].map(match => [match[1], match[2]]));
  const dark = tokens(":root"), light = tokens(':root[data-theme="light"]');
  // Layout tokens do not depend on the theme; app.mjs reads --page for the browser theme color.
  assert.deepEqual(Object.keys(light).sort(), Object.keys(dark).filter(name => !["--radius", "--sidebar"].includes(name)).sort());
  assert("--page" in light && "--page" in dark);
  const defined = new Set([...css.matchAll(/(--[\w-]+)\s*:/g)].map(match => match[1]));
  // graph.mjs sets --chalk on each tree.
  for (const [, name] of css.matchAll(/var\((--[\w-]+)/g)) assert(defined.has(name) || name === "--chalk", name);
});
