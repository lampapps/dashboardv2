import {
  setText, readStore, writeStore, reconcile, getJson, poll, bindSlashFocus, initThemeToggle, refreshRelative,
  fmtClock, el,
} from "./ui.js";
import { createCard, updateCard } from "./agent-card.js";
import { createJobsTable } from "./jobs-table.js";

const $ = (id) => document.getElementById(id);
const POLL_MS = 15000;
const RANGES = ["24h", "7d", "30d", "90d"];
const HOST = $("host").dataset.host;

const state = {
  range: RANGES.includes(readStore("agentRange")) ? readStore("agentRange") : "7d",
  data: null,
  etag: null,
  tz: "UTC",
  clockOffset: 0,
};
let requestSeq = 0;
const nowEstimate = () => Date.now() / 1000 + state.clockOffset;

const jobsTable = createJobsTable({
  table: $("jobs"), body: $("jobs-body"), empty: $("jobs-empty"), count: $("jobs-count"),
  getTz: () => state.tz, showHost: false,
});

function render(data) {
  const ctx = {
    data, tz: state.tz, now: nowEstimate, intraday: state.range === "24h",
    hostCounts: new Map([[HOST, data.agents.length]]),
  };
  reconcile($("agent-grid"), data.agents, {
    key: (agent) => agent.id,
    create: createCard,
    update: (card, agent) => updateCard(card, agent, ctx),
  });
  const failing = data.job_rows.filter((j) => ["failed", "error"].includes(j.last_status)).length;
  const bits = [`${data.agents.length} agent${data.agents.length === 1 ? "" : "s"}`,
    `${data.job_rows.length} job${data.job_rows.length === 1 ? "" : "s"}`];
  if (failing) bits.push(`${failing} failing`);
  setText($("h-summary"), bits.join(" · "));
  jobsTable.render(data.job_rows);
  refreshRelative(document, nowEstimate());
}

function showError(message) {
  const box = $("banners");
  if (!message) { box.replaceChildren(); return; }
  if (!box.firstChild || box.firstChild.textContent !== message) {
    const node = el("div", "banner banner-crit", message);
    node.setAttribute("role", "alert");
    box.replaceChildren(node);
  }
}

async function refresh(force) {
  const mine = ++requestSeq;
  try {
    const result = await getJson(`/api/ui/hosts/${encodeURIComponent(HOST)}?range=${state.range}`, force ? null : state.etag);
    if (mine !== requestSeq) return;
    showError("");
    if (!result.notModified) {
      state.data = result.data;
      state.tz = result.data.timezone;
      state.clockOffset = result.data.now - Date.now() / 1000;
      render(result.data);
      state.etag = result.etag; // only after a good render, so a failed one is retried
    }
    setText($("updated"), "Updated " + fmtClock(nowEstimate(), state.tz));
  } catch (e) {
    if (mine !== requestSeq) return;
    showError(e.message === "HTTP 404" ? "No agent reports from this host." : "Cannot load data from the dashboard service.");
  }
}

function markRange() {
  document.querySelectorAll("#host-ranges button").forEach((b) => {
    b.setAttribute("aria-pressed", b.dataset.range === state.range ? "true" : "false");
  });
}

initThemeToggle($("theme-toggle"));
markRange();
document.querySelectorAll("#host-ranges button").forEach((b) => {
  b.addEventListener("click", () => {
    state.range = b.dataset.range;
    writeStore("agentRange", state.range);
    markRange();
    refresh(true);
  });
});
$("job-search").addEventListener("input", (event) => jobsTable.setFilter(event.target.value));
bindSlashFocus($("job-search"));
poll(() => refresh(false), POLL_MS);
setInterval(() => { if (!document.hidden) refreshRelative(document, nowEstimate()); }, 15000);
