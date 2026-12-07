import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {BENIGN, corpus} from "./fixtures/web_views.mjs";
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
const pages = new Map(corpus(BENIGN, {empty:true}).map(([name, view]) => [name, String(view(m))]));
const page = name => pages.get(name);
// Opening tags with their attributes; enough for the generated markup.
const tags = markup => [...markup.matchAll(/<([a-zA-Z][\w-]*)((?:\s+[\w:-]+(?:="[^"]*")?)*)\s*\/?>/g)]
  .map(([, tag, attributes]) => ({tag, ...Object.fromEntries([...attributes.matchAll(/([\w:-]+)(?:="([^"]*)")?/g)]
    .map(([, name, value]) => [name, value ?? ""]))}));
const svg = new Set(["svg", "g", "circle", "path", "text", "title", "rect", "defs", "filter", "feTurbulence",
  "feDisplacementMap"]);

test("Navigation links keep a name when narrow layouts hide their text, and mark the current page", () => {
  const links = tags(page("shell:history")).filter(t => t.class?.startsWith("nav-link"));
  assert.deepEqual(links.map(t => t["aria-label"]), ["Projet", "Préparation", "Mission", "Résultats", "Historique",
    "Paramètres"]);
  assert.deepEqual(links.filter(t => t["aria-current"] === "page").map(t => t.href), ["#/history"]);
  const settings = tags(page("shell:settings")).find(t => t.href === "#/settings");
  assert.equal(settings["aria-current"], "page");
  assert.equal(settings.class, "nav-link active");
});

// shell() renders the dark-theme toggle; syncTheme in app.mjs sets its name, title and label for the
// current theme after every shell render. Node cannot import app.mjs: check that by hand in a browser.
test("The theme toggle is named by its visible label and describes its action in a title", () => {
  const html = page("shell:project");
  const toggle = tags(html).find(t => t["data-action"] === "toggle-theme");
  assert.equal(toggle["aria-label"], "Mode clair");
  assert.equal(toggle.title, "Passer au thème clair");
  assert(html.includes("<span>Mode clair</span></button>"));
});

test("The dropzone is a named group whose buttons stay the keyboard path to the file pickers", () => {
  const html = page("projectView:new");
  const zone = tags(html).find(t => t.id === "dropzone");
  assert.equal(zone.role, "group");
  assert.equal(zone["aria-label"], "Déposer ou choisir les fichiers du projet");
  assert(!("tabindex" in zone));
  const inside = html.slice(html.indexOf('id="dropzone"'), html.indexOf('id="files-input"'));
  for (const action of ["choose-files", "choose-folder"]) {
    assert(tags(inside).some(t => t.tag === "button" && t["data-action"] === action), action);
  }
});

test("Attachment buttons and history links say which item they act on", () => {
  const attach = tags(page("projectView:imported")).filter(t => t["data-action"] === "attach");
  assert.deepEqual(attach.map(t => t["aria-label"]), ["Ajouter : Cahier des charges", "Ajouter : Données de test"]);
  const history = page("historyView:rows");
  // aria-label rather than .sr-only text: an absolute box in the scrolled table widens narrow pages.
  assert(history.includes('<th aria-label="Action"></th>'));
  assert(!history.slice(history.indexOf("<table"), history.indexOf("</table>")).includes("sr-only"));
  const links = [...history.matchAll(/<a class="button ghost small-button" href="[^"]*" aria-label="([^"]*)">([^<]+)</g)];
  assert.equal(links.length, 8);
  assert(links.every(([, name, visible]) => name.startsWith(visible + " : ")));
  assert.deepEqual(links.slice(0, 2).map(([, name]) => name), ["Compléter : Projet A 0", "Ouvrir : Projet A 1"]);
  assert.equal(tags(history).find(t => t.id === "history-search")["aria-label"], "Rechercher un projet");
});

test("Trial tabs are wired to their panel and the selected tab labels it", () => {
  for (const tab of ["code", "diff", "tests", "measures", "analysis"]) {
    const all = tags(page("trialPane:" + tab));
    const list = all.find(t => t.role === "tablist"), panel = all.find(t => t.role === "tabpanel");
    const buttons = all.filter(t => t.role === "tab");
    assert.equal(list["aria-label"], "Preuves de la variante");
    assert.deepEqual(buttons.map(t => t.id), ["code", "diff", "tests", "measures", "analysis"].map(id => "trial-tab-" + id));
    assert(buttons.every(t => t["aria-controls"] === panel.id && panel.id === "trial-tabpanel"));
    assert.deepEqual(buttons.filter(t => t["aria-selected"] === "true").map(t => t.id), [panel["aria-labelledby"]]);
    assert.equal(panel["aria-labelledby"], "trial-tab-" + tab);
  }
});

// The app never passes a selected node to missionView: selectTrial in app.mjs sets .selected, aria-current
// and the #trial-status text when a trial opens. Node cannot import app.mjs: check that by hand in a
// browser. This test pins the markup those updates rely on.
test("Trees are named groups, a node passed as selected is current, and #trial-status precedes #trial-panel", () => {
  const html = page("missionView:running");
  const all = tags(html);
  assert(all.filter(t => t.tag === "svg" && t.class === "tree-svg").every(t => t.role === "group" && t["aria-label"]));
  assert.deepEqual(all.filter(t => t["aria-current"] === "true").map(t => t["data-node"]), ["c0ffeeb"]);
  assert(all.find(t => t["data-node"] === "c0ffeeb").class.includes("selected"));
  const status = all.find(t => t.id === "trial-status");
  assert.equal(status.role, "status");
  assert.equal(status.class, "sr-only");
  // showTrialTab re-renders #trial-panel: a status region inside it would lose its announcements.
  const at = html.indexOf('id="trial-status"');
  assert(at !== -1 && at < html.indexOf('id="trial-panel"'));
  assert(!tags(page("missionView:confirmed")).some(t => t["aria-current"] === "true"));
});

test("The events panel close button names the panel it closes", () => {
  const close = name => tags(page(name)).find(t => t["data-action"] === "hide-events")["aria-label"];
  assert.equal(close("eventsView:events"), "Fermer : Événements et décisions");
  assert.equal(close("eventsView:analyses"), "Fermer : Rapports d’analyste");
  assert(!("tabindex" in tags(page("missionView:running")).find(t => t.id === "events-panel")));
});

// A flat fake DOM with what focusKey and restoreFocus use; the escape is reversible like CSS.escape.
const cssEscape = value => value.replace(/["\\]/g, "\\$&"), cssUnescape = value => value.replace(/\\(.)/g, "$1");
const focused = [];
function fake(tag, {id = "", data = {}, name = ""} = {}) {
  const el = {tag, id, dataset:data, name, matches:selector => selector === tag};
  el.focus = options => focused.push({el, options});
  return el;
}
function selects(el, selector) {
  let match;
  if ((match = /^#(.+)$/.exec(selector))) return el.id === cssUnescape(match[1]);
  if ((match = /^\[data-(\w+)="(.*)"\]$/.exec(selector))) return el.dataset[match[1]] === cssUnescape(match[2]);
  if ((match = /^\[name="(.*)"\]$/.exec(selector))) return el.name === cssUnescape(match[1]);
  return el.tag === selector;
}
function scopeOf(elements) {
  const scope = {contains:el => el === scope || elements.includes(el),
    querySelectorAll:selector => elements.filter(el => selects(el, selector))};
  return scope;
}

test("A re-render keeps the focused control: id, data attribute, field name or summary, with its occurrence", () => {
  const markup = () => [fake("button", {id:"trial-tab-code", data:{tab:"code"}}),
    fake("button", {data:{action:"retry", node:"x"}}), fake("g", {data:{node:'T1"04'}}), fake("g", {data:{node:'T1"04'}}),
    fake("button", {data:{tab:"tests"}}), fake("input", {name:"benchmark_command"}), fake("summary"), fake("summary"),
    fake("div")];
  const before = markup(), scope = scopeOf(before), key = el => helpers.focusKey(scope, el, cssEscape);
  assert.deepEqual(key(before[0]), {selector:"#trial-tab-code", index:0});
  assert.deepEqual(key(before[1]), {selector:'[data-action="retry"]', index:0});
  assert.deepEqual(key(before[3]), {selector:'[data-node="T1\\"04"]', index:1});
  assert.deepEqual(key(before[4]), {selector:'[data-tab="tests"]', index:0});
  assert.deepEqual(key(before[5]), {selector:'[name="benchmark_command"]', index:0});
  assert.deepEqual(key(before[7]), {selector:"summary", index:1});
  // No focus, focus outside the scope, on the scope itself, or on an element that cannot be found again.
  for (const el of [null, fake("button", {id:"outside"}), scope, before[8]]) assert.equal(key(el), null);
  const after = markup(), next = scopeOf(after);
  focused.length = 0;
  assert.equal(helpers.restoreFocus(key(before[3]), next), true);
  assert.equal(helpers.restoreFocus(key(before[7]), next), true);
  assert.deepEqual(focused, [{el:after[3], options:{preventScroll:true}}, {el:after[7], options:{preventScroll:true}}]);
  for (const [lost, target] of [[null, next], [{selector:'[data-node="gone"]', index:0}, next],
    [key(before[3]), scopeOf(after.slice(0, 3))], [key(before[0]), null]]) {
    assert.equal(helpers.restoreFocus(lost, target), false);
  }
  assert.equal(focused.length, 2);
});

test("Focus moved to #main after a navigation draws no ring; the skip link keeps the browser's choice", () => {
  const app = readFileSync(new URL("../src/hpc_forest/webapp/static/app.mjs", import.meta.url), "utf8");
  assert.deepEqual([...app.matchAll(/main\(\)\?\.focus\(([^)]*)\)/g)].map(match => match[1]),
    ["{preventScroll:true,focusVisible:false}", ""]);
});

test("Every view names only elements that can carry a name and keeps the native tab order", () => {
  const named = new Set(["a", "button", "input", "select", "textarea", "nav", "section", "aside", "form", "main", "th"]);
  for (const [name, html] of pages) {
    for (const t of tags(html)) {
      if ("aria-label" in t && !svg.has(t.tag)) assert(named.has(t.tag) || t.role, name + " " + t.tag);
      if ("tabindex" in t) assert(t.tabindex === "-1" || t.tabindex === "0" && t.role === "button", name + " " + t.tag);
      if (t.role === "group" && t.tag !== "svg") assert(t["aria-label"], name);
    }
    assert.doesNotMatch(html, /aria-selected="(?!true"|false")/, name);
  }
  assert(tags(page("settingsView:configured")).filter(t => t.class === "model-efforts").every(t => t.role === "group"));
});
