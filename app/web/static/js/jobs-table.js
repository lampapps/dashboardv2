// The jobs table used on the Overview and the agent page: keyed rows, sorting, filtering.
import {
  el, setText, setClass, setStyle, setTitle, setHidden, setData, readStore, writeStore, reconcile,
  fmtDateTime, fmtShort, fmtDuration,
} from "./ui.js";
import { agentHref, bucketOf, hostHref, jobHref, groupBy, groupKey, setTypeBadge, typeOf, NO_TYPE_LABEL } from "./shared.js";

// Lower rank sorts first when ordering by status, so problems rise to the top.
const ATTENTION_RANK = { failed: 0, running: 1, stopped: 2, other: 3, purged: 4, success: 5 };

const SORTERS = {
  host: (a, b) => a.host.localeCompare(b.host) || a.job_name.localeCompare(b.job_name) || a.agent.localeCompare(b.agent),
  agent: (a, b) => a.agent.localeCompare(b.agent) || a.job_name.localeCompare(b.job_name) || a.host.localeCompare(b.host),
  job: (a, b) => a.job_name.localeCompare(b.job_name) || a.host.localeCompare(b.host) || a.agent.localeCompare(b.agent),
  last: (a, b) => a.last_started_at - b.last_started_at,
  next: (a, b) => (a.next_event_at ?? Infinity) - (b.next_event_at ?? Infinity),
  status: (a, b) => ATTENTION_RANK[bucketOf(a.last_status)] - ATTENTION_RANK[bucketOf(b.last_status)]
    || b.last_started_at - a.last_started_at,
};

// Orders rows by the chosen column; ties always fall back to host, then job, then agent, whatever the direction.
export function sortJobs(rows, key, dir) {
  const compare = SORTERS[key] || SORTERS.last;
  const sign = dir === "asc" ? 1 : -1;
  return rows.sort((a, b) => sign * compare(a, b) || SORTERS.host(a, b));
}

export function totalsText(counts) {
  const sums = { success: 0, purged: 0, failed: 0, stopped: 0, running: 0, other: 0 };
  Object.keys(counts).forEach((status) => { sums[bucketOf(status)] += counts[status]; });
  const text = [];
  if (sums.success) text.push(`${sums.success} ok`);
  if (sums.purged) text.push(`${sums.purged} purged`);
  if (sums.failed) text.push(`${sums.failed} failed`);
  if (sums.stopped) text.push(`${sums.stopped} stopped`);
  if (sums.running) text.push(`${sums.running} running`);
  if (sums.other) text.push(`${sums.other} other`);
  return text.join(" · ") || "–";
}

function createRow() {
  const tr = el("tr");
  const agent = el("td", "col-agent");
  const agentLink = el("a", "job-agent block-link");
  agent.append(agentLink);
  const job = el("td", "col-job");
  const jobLink = el("a", "job-name");
  const typeBadge = el("span", "badge");
  job.append(jobLink, " ", typeBadge);

  const last = el("td");
  const lastTop = el("div");
  const pill = el("span", "pill");
  const when = el("span", "when");
  lastTop.append(pill, when);
  const lastDetail = el("div", "sub");
  const lastError = el("div", "sub err");
  const progress = el("div", "progress");
  const bar = el("div");
  progress.append(bar);
  progress.hidden = true;
  last.append(lastTop, lastDetail, progress, lastError);

  const next = el("td");
  const nextTime = el("div", "tnum");
  const nextRel = el("div", "sub");
  next.append(nextTime, nextRel);

  const recent = el("td");
  const pips = el("div", "pips");
  recent.append(pips);

  tr.append(agent, job, last, next, recent);
  tr._refs = { agentLink, jobLink, typeBadge, pill, when, lastDetail, lastError, progress, bar, nextTime, nextRel, pips, pipSig: "" };
  return tr;
}

function createGroupRow(toggle) {
  const tr = el("tr", "group-row");
  const cell = el("td");
  cell.colSpan = 5;
  const button = el("button", "group-toggle");
  button.type = "button";
  const arrow = el("span", "group-arrow");
  const name = el("span", "group-name");
  button.append(arrow, name);
  button.addEventListener("click", () => toggle(tr._item));
  const link = el("a", "group-link sub", "open host");
  const summary = el("span", "sub");
  cell.append(button, summary, link);
  tr.append(cell);
  tr._refs = { name, summary, arrow, button, link };
  return tr;
}

function updateGroupRow(tr, group, collapsed) {
  tr._item = group;
  const r = tr._refs;
  setText(r.name, group.label || NO_TYPE_LABEL);
  setText(r.arrow, collapsed ? "▸" : "▾");
  r.button.setAttribute("aria-expanded", collapsed ? "false" : "true");
  const bits = [`${group.count} job${group.count === 1 ? "" : "s"}`];
  if (group.failing) bits.push(`${group.failing} failing`);
  setText(r.summary, bits.join(" · "));
  setHidden(r.link, group.field !== "host");
  if (group.field === "host") r.link.href = hostHref(group.label);
}

function updateRow(tr, job, tz) {
  const r = tr._refs;
  const bucket = bucketOf(job.last_status);
  setText(r.agentLink, job.agent);
  if (r.agentLink.getAttribute("href") !== agentHref(job.agent_id)) r.agentLink.href = agentHref(job.agent_id);
  setTitle(r.agentLink, `Host ${job.host}`);
  setTypeBadge(r.typeBadge, typeOf(job));
  setText(r.jobLink, job.job_name || "(unnamed)");
  if (r.jobLink.getAttribute("href") !== jobHref(job.agent_id, job.job_key)) r.jobLink.href = jobHref(job.agent_id, job.job_key);
  setText(r.pill, job.last_status);
  setClass(r.pill, "pill pill-" + bucket);
  setData(r.when, "ts", String(job.last_started_at));
  setText(r.lastError, bucket === "failed" && job.last_error ? job.last_error : "");

  const progress = job.last_progress;
  setHidden(r.progress, !progress);
  let detail = bucket === "running" || job.last_runtime_seconds === null ? "" : "took " + fmtDuration(job.last_runtime_seconds);
  if (progress) {
    const percent = progress.percent_complete;
    setStyle(r.bar, "width", percent === null ? "100%" : `${Math.max(0, Math.min(100, percent))}%`);
    const bits = [percent === null ? "running" : `${Math.round(percent)}%`];
    if (progress.eta_seconds) bits.push("ETA " + fmtDuration(progress.eta_seconds));
    if (progress.current_item) bits.push(progress.current_item);
    detail = bits.join(" · ");
  }
  setText(r.lastDetail, detail);

  if (job.next_event_at) {
    setText(r.nextTime, fmtShort(job.next_event_at, tz) + (job.schedule_drifted ? " ⚠" : ""));
    setTitle(r.nextTime, job.schedule_drifted ? "The last run did not match the reported schedule" : "");
    setData(r.nextRel, "ts", String(job.next_event_at));
  } else {
    setText(r.nextTime, "–");
    setTitle(r.nextTime, "");
    if (r.nextRel.dataset.ts !== undefined) delete r.nextRel.dataset.ts;
    setText(r.nextRel, "no schedule");
  }

  const signature = job.recent.map((run) => run.status + run.started_at).join();
  if (signature !== r.pipSig) {
    r.pipSig = signature;
    r.pips.replaceChildren(...job.recent.map((run) => {
      const pip = el("span", "pip pip-" + bucketOf(run.status));
      pip.title = `${fmtDateTime(run.started_at, tz)} · ${run.status}`;
      return pip;
    }));
  }
  setTitle(r.pips, totalsText(job.status_counts));
}

// Wires sorting on the table's [data-sort] buttons and renders rows into `body`.
// With showAgent false (a page about one host or agent) the Agent column is hidden.
export function createJobsTable({ table, body, empty, count, getTz, showAgent = true }) {
  table.classList.toggle("no-agent", !showAgent);
  const state = {
    jobs: [],
    filter: "",
    problemsOnly: false,
    type: "",
    group: "none",
    collapsed: new Set(readCollapsed()),
    // "host" is the key stored before the column became Agent.
    sort: { key: { host: "agent" }[readStore("sortKey")] || readStore("sortKey") || "last", dir: readStore("sortDir") || "desc" },
  };

  function readCollapsed() {
    try { return JSON.parse(readStore("jobCollapsed")) || []; } catch (e) { return []; }
  }

  const collapseId = (group) => group.field + "\u0000" + group.label;

  function toggle(group) {
    const id = collapseId(group);
    if (!state.collapsed.delete(id)) state.collapsed.add(id);
    writeStore("jobCollapsed", JSON.stringify([...state.collapsed]));
    render();
  }

  function visible() {
    const needle = state.filter.trim().toLowerCase();
    const rows = state.jobs.filter((j) => {
      if (needle && !(j.job_name + " " + j.host + " " + j.agent + " " + typeOf(j)).toLowerCase().includes(needle)) return false;
      if (state.type && typeOf(j) !== state.type) return false;
      if (state.problemsOnly && ["success", "purged", "running"].includes(bucketOf(j.last_status))) return false;
      return true;
    });
    return sortJobs(rows, state.sort.key, state.sort.dir);
  }

  function render(jobs) {
    if (jobs) state.jobs = jobs;
    const rows = visible();
    const summarize = (members) => ({ failing: members.filter((j) => bucketOf(j.last_status) === "failed").length });
    const grouped = state.group === "none" ? rows : groupBy(rows, state.group === "type" ? "job_type" : "host", summarize);
    // A collapsed group keeps its header and drops its rows.
    let hidden = false;
    const items = grouped.filter((item) => {
      if (item.group) hidden = state.collapsed.has(collapseId(item));
      return item.group || !hidden;
    });
    reconcile(body, items, {
      key: (item) => (item.group ? groupKey(item) : item.agent_id + "\u0000" + item.job_key),
      create: (item) => (item.group ? createGroupRow(toggle) : createRow()),
      update: (tr, item) => (item.group ? updateGroupRow(tr, item, state.collapsed.has(collapseId(item))) : updateRow(tr, item, getTz())),
    });
    setHidden(empty, rows.length > 0);
    setText(empty, state.jobs.length ? "No jobs match the filter." : "No runs have been reported yet.");
    const total = state.jobs.length;
    setText(count, rows.length === total ? `${total} job${total === 1 ? "" : "s"}` : `${rows.length} of ${total} jobs`);
    table.querySelectorAll("th[aria-sort]").forEach((th) => {
      const button = th.querySelector("[data-sort]");
      const active = button && button.dataset.sort === state.sort.key;
      th.setAttribute("aria-sort", active ? (state.sort.dir === "asc" ? "ascending" : "descending") : "none");
    });
  }

  table.querySelectorAll("[data-sort]").forEach((button) => {
    button.addEventListener("click", () => {
      const key = button.dataset.sort;
      const dir = state.sort.key === key ? (state.sort.dir === "asc" ? "desc" : "asc") : (key === "last" ? "desc" : "asc");
      state.sort = { key, dir };
      writeStore("sortKey", key);
      writeStore("sortDir", dir);
      render();
    });
  });

  return {
    render,
    setFilter(text) { state.filter = text; render(); },
    setProblemsOnly(value) { state.problemsOnly = value; render(); },
    setType(value) { state.type = value; render(); },
    setGroup(value) { state.group = value === "host" || value === "type" ? value : "none"; render(); },
  };
}
