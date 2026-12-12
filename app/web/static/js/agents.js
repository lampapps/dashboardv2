import {
  el, setText, setHidden, readStore, writeStore, reconcile, getJson, poll, bindSlashFocus,
  initThemeToggle, refreshRelative, fmtClock,
} from "./ui.js";
import { anchorId, groupBy, groupKey, hostHref } from "./shared.js";
import { createCard, updateCard } from "./agent-card.js";

const $ = (id) => document.getElementById(id);
const POLL_MS = 15000;
const RANGES = ["24h", "7d", "30d", "90d"];

const state = {
  range: RANGES.includes(readStore("agentRange")) ? readStore("agentRange") : "7d",
  group: readStore("agentGroup") === "none" ? "none" : "host",
  filter: "",
  problemsOnly: readStore("agentProblems") === "1",
  data: null,
  etag: null,
  tz: "UTC",
  clockOffset: 0,
  connectionError: false,
};
let requestSeq = 0;

const nowEstimate = () => Date.now() / 1000 + state.clockOffset;
const rangeIsIntraday = () => state.range === "24h";

// ---------------------------------------------------------------- render and fetch

function cardContext(data) {
  const hostCounts = new Map();
  data.agents.forEach((a) => hostCounts.set(a.host, (hostCounts.get(a.host) || 0) + 1));
  return { data, tz: state.tz, now: nowEstimate, intraday: rangeIsIntraday(), hostCounts };
}

function createGroupHead() {
  const head = el("div", "group-head");
  const name = el("a", "group-name");
  const summary = el("span", "sub");
  head.append(name, summary);
  head._refs = { name, summary };
  return head;
}

function updateGroupHead(head, group) {
  setText(head._refs.name, group.label);
  head._refs.name.href = hostHref(group.label);
  head.id = anchorId(group.label);
  const bits = [`${group.count} agent${group.count === 1 ? "" : "s"}`];
  if (group.down) bits.push(`${group.down} down`);
  if (group.jobs) bits.push(`${group.jobs} job${group.jobs === 1 ? "" : "s"}`);
  if (group.failing) bits.push(`${group.failing} failing`);
  setText(head._refs.summary, bits.join(" · "));
}

const isProblem = (a) => a.status === "down" || a.status === "unknown" || a.jobs.failing > 0;

function visibleAgents(data) {
  const needle = state.filter.trim().toLowerCase();
  return data.agents.filter((a) => {
    if (state.problemsOnly && !isProblem(a)) return false;
    if (!needle) return true;
    const jobs = a.jobs.list.map((j) => `${j.job_name} ${j.job_type}`).join(" ");
    return `${a.name} ${a.host} ${a.agent_type || ""} ${jobs}`.toLowerCase().includes(needle);
  });
}

function renderHostNav(items) {
  const nav = $("host-nav");
  const groups = items.filter((i) => i.group);
  const signature = groups.map((g) => g.label).join("\u0000");
  setHidden(nav, groups.length < 2);
  if (nav.dataset.sig === signature) return;
  nav.dataset.sig = signature;
  nav.replaceChildren(el("span", "sub", "Jump to"), ...groups.map((g) => {
    const link = el("a", null, g.label);
    link.href = "#" + anchorId(g.label);
    return link;
  }));
}

function render(data) {
  const agents = visibleAgents(data);
  const ctx = cardContext(data);
  const items = state.group === "host"
    ? groupBy(agents, "host", (members) => ({
      down: members.filter((a) => a.status === "down").length,
      jobs: members.reduce((n, a) => n + a.jobs.total, 0),
      failing: members.reduce((n, a) => n + a.jobs.failing, 0),
    }))
    : agents;
  renderHostNav(items);
  reconcile($("agent-grid"), items, {
    key: (item) => (item.group ? groupKey(item) : item.id),
    create: (item) => (item.group ? createGroupHead() : createCard()),
    update: (node, item) => (item.group ? updateGroupHead(node, item) : updateCard(node, item, ctx)),
  });
  setHidden($("agents-empty"), data.agents.length > 0);
  setHidden($("agents-nomatch"), agents.length > 0 || data.agents.length === 0);
  const active = data.agents.filter((a) => a.status !== "disabled");
  const up = active.filter((a) => a.status === "up").length;
  setText($("agents-summary"), active.length ? `${up} of ${active.length} reporting` : "");
  refreshRelative($("agent-grid"), nowEstimate());
}

function renderBanner() {
  const box = $("banners");
  if (state.connectionError && !box.firstChild) {
    const node = el("div", "banner banner-crit", "Cannot load data from the dashboard service.");
    node.setAttribute("role", "alert");
    box.append(node);
  } else if (!state.connectionError) {
    box.replaceChildren();
  }
}

async function refresh(force) {
  const mine = ++requestSeq;
  try {
    const result = await getJson(`/api/ui/agents?range=${state.range}`, force ? null : state.etag);
    if (mine !== requestSeq) return;
    state.connectionError = false;
    if (!result.notModified) {
      state.data = result.data;
      state.tz = result.data.timezone;
      state.clockOffset = result.data.now - Date.now() / 1000;
      render(result.data);
      state.etag = result.etag; // only after a good render, so a failed one is retried
    }
    renderBanner();
    setText($("updated"), "Updated " + fmtClock(nowEstimate(), state.tz));
  } catch (e) {
    if (mine !== requestSeq) return;
    state.connectionError = true;
    renderBanner();
  }
}

function markRange() {
  document.querySelectorAll("#agent-ranges button").forEach((b) => {
    b.setAttribute("aria-pressed", b.dataset.range === state.range ? "true" : "false");
  });
}

initThemeToggle($("theme-toggle"));
markRange();
$("agent-group").value = state.group;
$("agent-search").addEventListener("input", (event) => {
  state.filter = event.target.value;
  if (state.data) render(state.data);
});
bindSlashFocus($("agent-search"));
$("agent-problems").checked = state.problemsOnly;
$("agent-problems").addEventListener("change", (event) => {
  state.problemsOnly = event.target.checked;
  writeStore("agentProblems", state.problemsOnly ? "1" : "0");
  if (state.data) render(state.data);
});
$("agent-group").addEventListener("change", (event) => {
  state.group = event.target.value === "none" ? "none" : "host";
  writeStore("agentGroup", state.group);
  if (state.data) render(state.data);
});
document.querySelectorAll("#agent-ranges button").forEach((b) => {
  b.addEventListener("click", () => {
    state.range = b.dataset.range;
    writeStore("agentRange", state.range);
    markRange();
    refresh(true);
  });
});
poll(() => refresh(false), POLL_MS);
setInterval(() => { if (!document.hidden) refreshRelative($("agent-grid"), nowEstimate()); }, 15000);
