// Page-level constants and helpers shared by the pages (status vocabulary, links, the status timeline).
import { setClass, setStyle, setTitle, setText, setHidden, el, fmtDateTime, fmtDuration } from "./ui.js";

// Run statuses as agents report them, folded into the six display buckets (mirrors the server).
export const BUCKET_OF = {
  success: "success", completed: "success", purged: "purged",
  failed: "failed", error: "failed", stopped: "stopped", running: "running",
};
export const bucketOf = (status) => BUCKET_OF[status] || "other";

export const AGENT_STATUS_LABEL = { up: "Up", down: "Down", new: "New", disabled: "Disabled", unknown: "No data" };

// Pages are addressed by the agent's id and the job's key, which never change when a name does.
export const agentHref = (agentId) => `/agents/${encodeURIComponent(agentId)}`;
export const jobHref = (agentId, jobKey) => `${agentHref(agentId)}/jobs/${encodeURIComponent(jobKey)}`;

export const HOST_SOURCE_LABEL = {
  reported: "reported by the agent", configured: "set in agents.yaml", agent: "the agent name; none reported or configured",
};

// "update v0.9.1 available" for an agent card's meta line, or null when it is not behind. The dashboard only shows
// this; the update itself is run on the agent's host.
export const updateText = (update) => (update && update.available ? `update ${update.latest} available` : null);

export const groupKey = (item) => "\u0001group\u0000" + item.label;

// The Agents page filtered to one host.
export const hostHref = (host) => `/agents?host=${encodeURIComponent(host)}`;

// Job types as agents report them ("restic", "rsync"); empty when the agent does not say.
export const NO_TYPE_LABEL = "Unknown type";
export const typeOf = (job) => job.job_type || "";

// "4 restic · 2 rsync" from a {type: count} map, biggest first; "" when there are none.
export function typeSummary(types) {
  return Object.entries(types || {})
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
    .map(([type, count]) => `${count} ${type}`).join(" · ");
}

// An id-safe anchor for a group label, e.g. "P3 Tiny" -> "host-p3-tiny".
export const anchorId = (label) => "host-" + (String(label).toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "x");

// Fills the breadcrumb's host link (ids crumb-host and crumb-host-sep) once the host is known.
export function setHostCrumb(host) {
  const link = document.getElementById("crumb-host");
  const sep = document.getElementById("crumb-host-sep");
  setText(link, host);
  link.href = hostHref(host);
  setHidden(link, false);
  setHidden(sep, false);
}

// A small "restic"/"rsync" tag; hidden while the agent has not said what the job is.
export function setTypeBadge(node, type) {
  setText(node, type || "");
  setHidden(node, !type);
  setClass(node, "badge badge-" + (type === "restic" || type === "rsync" ? type : "other"));
}

// Inserts a {group: true, label, count, ...summarize(members)} header before each group's rows, grouped by
// row[field] ("host" or "job_type"). Groups come out alphabetically (rows with no value last); rows keep their
// incoming order within a group.
export function groupBy(rows, field, summarize = () => ({})) {
  const groups = new Map();
  rows.forEach((row) => {
    const label = row[field] || "";
    if (!groups.has(label)) groups.set(label, []);
    groups.get(label).push(row);
  });
  const items = [];
  [...groups.keys()].sort((a, b) => (a === "") - (b === "") || a.localeCompare(b)).forEach((label) => {
    const members = groups.get(label);
    items.push({ group: true, label, field, count: members.length, ...summarize(members) }, ...members);
  });
  return items;
}

// Segments are positioned by percentage of the range and reused in place on every update.
export function syncTimeline(container, spans, start, end, tz) {
  const total = end - start;
  while (container.children.length > spans.length) container.lastElementChild.remove();
  while (container.children.length < spans.length) container.append(el("span", "seg"));
  spans.forEach(([begin, finish, status], i) => {
    const seg = container.children[i];
    setClass(seg, "seg seg-" + status);
    setStyle(seg, "left", `${((begin - start) / total) * 100}%`);
    setStyle(seg, "width", `${((finish - begin) / total) * 100}%`);
    setTitle(seg, `${AGENT_STATUS_LABEL[status]} · ${fmtDateTime(begin, tz)} to ${fmtDateTime(finish, tz)} (${fmtDuration(finish - begin)})`);
  });
}
