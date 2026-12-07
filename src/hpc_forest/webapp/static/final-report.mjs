import {html, badge} from "./helpers.mjs";

// The server fills the fixed template of the end-of-campaign report (final_report.py): every value
// arrives as display text. This module only lays the blocks out; it computes and words nothing.
// A block kind it does not know is skipped, so a newer server never breaks the page.
const titled=(block,body)=>html`${block.title?html`<h4>${block.title}</h4>`:""}${body}`;
const side=(block,index)=>(block.numeric||[]).includes(index)?html` class="numeric"`:"";
const layouts={
  fields:block=>html`<dl class="key-values">${block.rows.map(row=>html`<div><dt>${row.label}</dt><dd>${row.code?html`<code>${row.value}</code>`:row.value}</dd></div>`)}</dl>`,
  list:block=>titled(block,html`<ul class="report-list">${block.items.map(item=>html`<li>${item}</li>`)}</ul>`),
  quote:block=>titled(block,html`<blockquote class="report-quote">${block.text}</blockquote>`),
  note:block=>html`<p class="report-note">${block.text}</p>`,
  table:block=>html`<div class="table-scroll"><table class="report-table"><thead><tr>${block.columns.map((column,index)=>html`<th${side(block,index)}>${column}</th>`)}</tr></thead><tbody>${block.rows.map(row=>html`<tr>${row.map((cell,index)=>html`<td${side(block,index)}>${cell}</td>`)}</tr>`)}</tbody></table></div>`,
};

export function finalReport(report) {
  if(!report) return html``;
  const sections=report.sections.map(section=>html`<section class="report-section${section.wide?" wide":""}"><h3>${section.title}</h3>${section.blocks.map(block=>layouts[block.kind]?.(block))}</section>`);
  return html`<section class="card final-report" aria-labelledby="final-report-title"><div class="card-title"><h2 id="final-report-title">Rapport de fin</h2>${badge(report.state,report.verdict)}</div><p class="report-summary">${report.summary}</p><div class="report-sections">${sections}</div></section>`;
}
