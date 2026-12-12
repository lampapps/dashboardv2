// One agent's card, shared by the Agents page and the host page.
import {
  el, setText, setClass, setTitle, setHidden, setData, reconcile, refreshRelative, fmtDateTime, fmtRelative, fmtShort,
  fmtTick, fmtPercent, jobConfigRows,
} from "./ui.js";
import {
  AGENT_STATUS_LABEL as STATUS_LABEL, agentHref, hostHref, bucketOf, HOST_SOURCE_LABEL, setTypeBadge, syncTimeline,
  typeSummary, jobHref, updateText,
} from "./shared.js";

function fact(list, label) {
  const dt = el("dt", null, label);
  const dd = el("dd");
  list.append(dt, dd);
  return dd;
}

export function createCard() {
  const card = el("article", "agent-card");

  const head = el("div", "agent-head");
  const name = el("h3", "agent-name");
  const nameLink = el("a");
  const pill = el("span", "pill");
  name.append(nameLink);
  head.append(name, pill);
  const meta = el("div", "sub");
  const metaText = el("span");
  const metaUpdate = el("span", "update-note");
  meta.append(metaText, metaUpdate);

  const uptimeRow = el("div", "uptime-row");
  const uptime = el("span", "uptime-value tnum");
  const uptimeLabel = el("span", "sub");
  uptimeRow.append(uptime, uptimeLabel);
  const timeline = el("div", "timeline");
  timeline.setAttribute("role", "img");
  const axis = el("div", "timeline-axis sub");
  const axisStart = el("span");
  const axisEnd = el("span", null, "now");
  axis.append(axisStart, axisEnd);

  const facts = el("dl", "facts");
  const host = fact(facts, "Host");
  const hostLink = el("a");
  host.append(hostLink);
  const lastContact = fact(facts, "Last contact");
  const jobs = fact(facts, "Jobs");
  const lastRun = fact(facts, "Last run");
  const lastRunPill = el("span", "pill");
  const lastRunText = el("span");
  lastRun.append(lastRunPill, lastRunText);

  // Always visible: each job with its type, last result and next run; the schedule and paths stay under Configuration.
  const jobList = el("ul", "job-mini");

  const details = el("details", "config");
  details.append(el("summary", null, "Configuration"));
  const cfg = el("dl", "facts");
  const refs = {
    enabled: fact(cfg, "Enabled"), grace: fact(cfg, "Grace period"), alerts: fact(cfg, "Offline alerts"),
    ip: fact(cfg, "Allowed IP"), notes: fact(cfg, "Notes"),
  };
  details.append(cfg);
  // Below the two-column facts, not inside them, so long paths get the whole card width.
  refs.jobsConfig = el("div", "config-jobs");
  details.append(el("div", "config-jobs-label", "Jobs"), refs.jobsConfig);

  card.append(head, meta, uptimeRow, timeline, axis, facts, jobList, details);
  card._refs = {
    nameLink, pill, meta, metaText, metaUpdate, uptime, uptimeLabel, timeline, axisStart, host, hostLink, lastContact,
    jobs, jobList, lastRunPill, lastRunText, lastRun, ...refs,
  };
  return card;
}

function createJobItem() {
  const li = el("li");
  const link = el("a", "job-name");
  const badge = el("span", "badge");
  const pill = el("span", "pill");
  const when = el("span", "sub");
  li.append(link, badge, pill, when);
  li._refs = { link, badge, pill, when };
  return li;
}

function updateJobItem(li, job, agentId, ctx) {
  const r = li._refs;
  setText(r.link, job.job_name || "(unnamed)");
  r.link.href = jobHref(agentId, job.job_key);
  setTypeBadge(r.badge, job.job_type);
  setHidden(r.pill, !job.last_status);
  if (job.last_status) {
    setText(r.pill, job.last_status);
    setClass(r.pill, "pill pill-" + bucketOf(job.last_status));
  }
  if (job.next_event_at) {
    setTitle(r.when, "Next run " + fmtDateTime(job.next_event_at, ctx.tz));
    setData(r.when, "ts", String(job.next_event_at));
    setData(r.when, "prefix", "next ");
  } else {
    if (r.when.dataset.ts !== undefined) delete r.when.dataset.ts;
    setTitle(r.when, "");
    setText(r.when, job.last_status ? "no schedule" : "no runs yet");
  }
}

// `ctx`: {data, tz, now() -> epoch seconds, intraday, hostCounts: Map host -> agents on it}
export function updateCard(card, agent, ctx) {
  const r = card._refs;
  const data = ctx.data;
  // With several agents on one host the agent name tells the cards apart; otherwise the host is the better title.
  const sharedHost = (ctx.hostCounts.get(agent.host) || 0) > 1;
  const title = sharedHost ? agent.name : agent.host;
  setText(r.nameLink, title);
  if (r.nameLink.getAttribute("href") !== agentHref(agent.id)) r.nameLink.href = agentHref(agent.id);
  setTitle(r.nameLink, sharedHost ? "" : `Agent ${agent.name}`);
  setText(r.pill, STATUS_LABEL[agent.status]);
  setClass(r.pill, "pill pill-" + agent.status);
  const meta = [sharedHost || agent.name === agent.host ? null : "agent " + agent.name, agent.agent_type, agent.version ? "v" + agent.version : null];
  if (agent.since && agent.status !== "up") meta.push(`${STATUS_LABEL[agent.status].toLowerCase()} since ${fmtShort(agent.since, ctx.tz)}`);
  const update = updateText(agent.update);
  setText(r.metaText, meta.filter(Boolean).join(" · "));
  setText(r.metaUpdate, update ? (meta.some(Boolean) ? " · " : "") + update : "");

  setText(r.hostLink, agent.host);
  if (r.hostLink.getAttribute("href") !== hostHref(agent.host)) r.hostLink.href = hostHref(agent.host);
  setTitle(r.host, "Host " + HOST_SOURCE_LABEL[agent.host_source]);
  setText(r.uptime, agent.uptime === null ? "–" : fmtPercent(agent.uptime));
  setText(r.uptimeLabel, agent.uptime === null ? "no up/down history in this range" : `up over the last ${data.range}`);
  syncTimeline(r.timeline, agent.spans, data.start, data.end, ctx.tz);
  setText(r.axisStart, fmtTick(data.start, ctx.tz, ctx.intraday));

  if (agent.last_heartbeat) {
    setData(r.lastContact, "ts", String(agent.last_heartbeat));
    setTitle(r.lastContact, fmtDateTime(agent.last_heartbeat, ctx.tz));
  } else {
    if (r.lastContact.dataset.ts !== undefined) delete r.lastContact.dataset.ts;
    setText(r.lastContact, "never");
  }
  const jobs = agent.jobs;
  const bits = [];
  if (jobs.total) bits.push(`${jobs.total} job${jobs.total === 1 ? "" : "s"}`);
  const types = typeSummary(jobs.types);
  if (types) bits.push(types);
  if (jobs.failing) bits.push(`${jobs.failing} failing`);
  setText(r.jobs, bits.length ? bits.join(" · ") : "none yet");

  const run = agent.last_run;
  setHidden(r.lastRunPill, !run);
  if (run) {
    setText(r.lastRunPill, run.status);
    setClass(r.lastRunPill, "pill pill-" + bucketOf(run.status));
    const prefix = ` ${run.job_name || "(unnamed)"} · `;
    setData(r.lastRunText, "ts", String(run.started_at));
    setData(r.lastRunText, "prefix", prefix);
    setText(r.lastRunText, prefix + fmtRelative(run.started_at, ctx.now()));
  } else {
    setText(r.lastRunText, "–");
  }

  reconcile(r.jobList, jobs.list, {
    key: (job) => job.job_key,
    create: createJobItem,
    update: (li, job) => updateJobItem(li, job, agent.id, ctx),
  });
  setHidden(r.jobList, !jobs.list.length);
  refreshRelative(r.jobList, ctx.now());

  const cfg = agent.config;
  setText(r.enabled, cfg.enabled ? "yes" : "no");
  setText(r.grace, `${cfg.grace_minutes} min`);
  setText(r.alerts, cfg.offline_alerts ? "on" : "off");
  setText(r.ip, cfg.allowed_ip || "any");
  setText(r.notes, cfg.notes || "–");
  renderJobsConfig(r.jobsConfig, agent.jobs_config);
}

// Rebuilt only when the jobs change, so the 15 s refresh never flickers an open card.
function renderJobsConfig(container, jobs) {
  const key = JSON.stringify(jobs);
  if (container.dataset.jobs === key) return;
  container.dataset.jobs = key;
  container.replaceChildren();
  if (!jobs.length) {
    container.textContent = "–";
    return;
  }
  for (const job of jobs) {
    const block = el("div", "job-config");
    const name = el("div", "job-config-name", job.job_name);
    const badge = el("span", "badge");
    setTypeBadge(badge, job.job_type);
    name.append(" ", badge);
    block.append(name);
    const list = el("dl", "facts");
    for (const row of jobConfigRows(job)) {
      if (row.heading !== undefined) list.append(el("dt", "job-config-target", row.heading));
      else list.append(el("dt", null, row.label), el("dd", null, row.text));
    }
    block.append(list);
    container.append(block);
  }
}
