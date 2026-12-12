import assert from "node:assert/strict";
import { test } from "node:test";

import {
  fmtDateTime, fmtClock, fmtShort, fmtDayLabel, fmtDuration, fmtRelative, fmtPercent, fmtBytes, fmtTick,
  niceByteTicks, tickValues, reconcile, singlePointRange, jobConfigRows,
} from "../../app/web/static/js/ui.js";
import {
  bucketOf, agentHref, jobHref, groupBy, groupKey, updateText, hostHref, typeSummary, anchorId,
} from "../../app/web/static/js/shared.js";
import { totalsText, sortJobs } from "../../app/web/static/js/jobs-table.js";

// 2026-01-15 12:00:00 UTC = 17:30 in Asia/Kolkata
const TS = Date.UTC(2026, 0, 15, 12, 0, 0) / 1000;

test("date and time formatting uses the given timezone", () => {
  assert.equal(fmtClock(TS, "Asia/Kolkata"), "17:30:00");
  assert.equal(fmtDateTime(TS, "UTC").startsWith("2026-01-15 12:00:00"), true);
  assert.equal(fmtShort(TS, "Asia/Kolkata"), "Jan 15, 17:30");
});

test("day labels are calendar days and do not shift with the viewer's timezone", () => {
  assert.equal(fmtDayLabel("2026-11-09"), "Nov 9");
  assert.equal(fmtDayLabel("2026-01-01"), "Jan 1");
});

test("a job's card rows list its schedule, source and destination", () => {
  const single = jobConfigRows({
    job_name: "jim-home", schedules: [{ cron: "0 0 * * *", enabled: true }],
    targets: [{ label: "jim-home", source: "/home/jim", destination: "s3:bucket/jim" }],
  });
  assert.deepEqual(single, [
    { label: "Schedule", text: "0 0 * * * (enabled)" }, { label: "Source", text: "/home/jim" },
    { label: "Destination", text: "s3:bucket/jim" },
  ]);
});

test("a job with several targets gets a heading per target, and missing data shows a dash", () => {
  const rows = jobConfigRows({
    job_name: "sync", schedules: [],
    targets: [{ label: "a", source: "/a", destination: "nas:a" }, { label: "b", source: "nas:b", destination: "" }],
  });
  assert.deepEqual(rows.map((r) => r.heading ?? `${r.label}=${r.text}`), [
    "Schedule=none", "a", "Source=/a", "Destination=nas:a", "b", "Source=nas:b", "Destination=–",
  ]);
  assert.deepEqual(jobConfigRows({ job_name: "x", schedules: [], targets: [] }).map((r) => r.text),
    ["none", "–", "–"]);
});

test("each reported schedule is marked enabled or disabled", () => {
  const text = (schedules) => jobConfigRows({ job_name: "j", schedules, targets: [] })[0].text;
  assert.equal(text([{ cron: "0 2 * * *", enabled: true }, { cron: "0 9 * * 1", enabled: false }]),
    "0 2 * * * (enabled)\n0 9 * * 1 (disabled)");
  assert.equal(text([{ cron: "0 2 * * *", enabled: false }]), "0 2 * * * (disabled)");
  assert.equal(text([]), "none");
  assert.equal(text(undefined), "none");
});

test("durations", () => {
  assert.equal(fmtDuration(5), "5 s");
  assert.equal(fmtDuration(125), "2 min 5 s");
  assert.equal(fmtDuration(3725), "1 h 2 min");
  assert.equal(fmtDuration(-3), "0 s");
});

test("relative times", () => {
  assert.equal(fmtRelative(1000, 1010), "just now");
  assert.equal(fmtRelative(1000 + 20, 1000), "in a moment");
  assert.equal(fmtRelative(0, 300), "5 min ago");
  assert.equal(fmtRelative(10800, 0), "in 3 h");
  assert.equal(fmtRelative(0, 2 * 86400), "2 d ago");
});

test("bytes use binary units and keep a readable number of digits", () => {
  assert.equal(fmtBytes(0), "0 B");
  assert.equal(fmtBytes(1023), "1023 B");
  assert.equal(fmtBytes(1536), "1.5 KiB");
  assert.equal(fmtBytes(5 * 1024 ** 3), "5.0 GiB");
  assert.equal(fmtBytes(250 * 1024 ** 4), "250 TiB");
  assert.equal(fmtBytes(3.2 * 1024 ** 4), "3.2 TiB");
  assert.equal(fmtBytes(null), "–");
  assert.equal(fmtBytes(-1536), "-1.5 KiB");
});

test("tick values fall on local midnights of the given timezone", () => {
  const min = Date.UTC(2026, 0, 10, 3, 0, 0) / 1000;
  const max = Date.UTC(2026, 0, 14, 3, 0, 0) / 1000;
  const ticks = tickValues(min, max, 86400, "Asia/Kolkata");
  assert.equal(ticks.length, 4);
  ticks.forEach((t) => assert.equal(fmtClock(t, "Asia/Kolkata"), "00:00:00"));
  assert.ok(ticks.every((t) => t >= min && t <= max));
});

test("tick labels switch between clock times and calendar days", () => {
  assert.equal(fmtTick(TS, "Asia/Kolkata", true), "17:30");
  assert.equal(fmtTick(TS, "Asia/Kolkata", false), "Jan 15");
});

test("nice byte ticks are evenly spaced round numbers of the largest unit", () => {
  const GiB = 1024 ** 3;
  const TiB = 1024 ** 4;
  const a = niceByteTicks(0, 10 * GiB);
  assert.deepEqual(a.ticks.map((t) => t / GiB), [0, 2, 4, 6, 8, 10]);
  assert.equal(a.digits, 0);

  const b = niceByteTicks(3.0 * TiB, 3.6 * TiB);
  const labels = b.ticks.map((t) => fmtBytes(t, b.digits));
  assert.ok(b.ticks.length >= 3 && b.ticks.length <= 10);
  assert.equal(new Set(labels).size, labels.length, "neighbouring ticks must read differently");
  assert.ok(b.ticks.every((t) => t >= 3.0 * TiB * 0.999 && t <= 3.6 * TiB * 1.001));

  const gaps = b.ticks.slice(1).map((t, i) => t - b.ticks[i]);
  assert.ok(gaps.every((g) => Math.abs(g - gaps[0]) < 1));

  assert.deepEqual(niceByteTicks(5, 5).ticks, []);
});

test("explicit digits override the automatic precision", () => {
  assert.equal(fmtBytes(3.25 * 1024 ** 4, 2), "3.25 TiB");
  assert.equal(fmtBytes(512, 2), "512 B");
});

test("run statuses fold into display buckets like the server does", () => {
  assert.equal(bucketOf("completed"), "success");
  assert.equal(bucketOf("purged"), "purged");
  assert.equal(bucketOf("error"), "failed");
  assert.equal(bucketOf("running"), "running");
  assert.equal(bucketOf("skipped"), "other");
  assert.equal(bucketOf(undefined), "other");
});

test("links use the agent id and the job key, escaped", () => {
  assert.equal(agentHref("3f2a-1"), "/agents/3f2a-1");
  assert.equal(agentHref("a b"), "/agents/a%20b");
  assert.equal(jobHref("3f2a-1", "photos & docs/2026"), "/agents/3f2a-1/jobs/photos%20%26%20docs%2F2026");
});

test("status totals text groups statuses and omits zeros", () => {
  assert.equal(totalsText({ success: 5, completed: 1, failed: 1, error: 1 }), "6 ok · 2 failed");
  assert.equal(totalsText({ running: 1 }), "1 running");
  assert.equal(totalsText({ success: 2, purged: 3 }), "2 ok · 3 purged");
  assert.equal(totalsText({}), "–");
});

test("percent", () => {
  assert.equal(fmtPercent(null), "–");
  assert.equal(fmtPercent(0.9667), "96.7%");
  assert.equal(fmtPercent(1), "100%");
});

// A tiny stand-in for a DOM parent: enough of the API that reconcile() uses.
function fakeParent() {
  const parent = {
    nodes: [],
    moves: 0,
    get children() { return this.nodes; },
    insertBefore(node, ref) {
      const at = this.nodes.indexOf(node);
      if (at >= 0) this.nodes.splice(at, 1);
      const to = ref ? this.nodes.indexOf(ref) : this.nodes.length;
      this.nodes.splice(to, 0, node);
      this.moves += 1;
    },
  };
  return parent;
}

function fakeNode(key) {
  const node = { dataset: { key }, removed: false, updates: 0 };
  node.remove = function remove() { this.removed = true; parent.nodes.splice(parent.nodes.indexOf(this), 1); };
  return node;
}

let parent;
const hooks = (created) => ({
  key: (item) => item.id,
  create: (item) => { created.push(item.id); return fakeNode(item.id); },
  update: (node) => { node.updates += 1; },
});

test("reconcile creates, reuses, reorders and removes by key", () => {
  parent = fakeParent();
  const created = [];
  reconcile(parent, [{ id: "a" }, { id: "b" }, { id: "c" }], hooks(created));
  assert.deepEqual(parent.nodes.map((n) => n.dataset.key), ["a", "b", "c"]);
  const first = parent.nodes[0];

  parent.moves = 0;
  reconcile(parent, [{ id: "a" }, { id: "b" }, { id: "c" }], hooks(created));
  assert.equal(parent.moves, 0, "unchanged order must not touch the DOM");
  assert.equal(parent.nodes[0], first, "existing nodes are reused");
  assert.deepEqual(created, ["a", "b", "c"]);

  reconcile(parent, [{ id: "c" }, { id: "a" }, { id: "d" }], hooks(created));
  assert.deepEqual(parent.nodes.map((n) => n.dataset.key), ["c", "a", "d"]);
  assert.deepEqual(created, ["a", "b", "c", "d"]);
  assert.equal(parent.nodes[1], first);
});

test("groupBy puts a header before each group's rows, groups alphabetical, row order kept", () => {
  const rows = [
    { host: "P3Tiny", job: "b", bad: 1 }, { host: "NAS1", job: "a", bad: 0 }, { host: "P3Tiny", job: "a", bad: 0 },
  ];
  const items = groupBy(rows, "host", (members) => ({ bad: members.reduce((n, r) => n + r.bad, 0) }));
  assert.deepEqual(items.map((i) => (i.group ? `# ${i.label} ${i.count} ${i.bad}` : `${i.host}/${i.job}`)),
    ["# NAS1 1 0", "NAS1/a", "# P3Tiny 2 1", "P3Tiny/b", "P3Tiny/a"]);
  assert.deepEqual(groupBy([], "host"), []);
});

test("groupBy puts rows without a value last", () => {
  const items = groupBy([{ job_type: "" }, { job_type: "rsync" }, { job_type: "restic" }], "job_type");
  assert.deepEqual(items.filter((i) => i.group).map((i) => i.label), ["restic", "rsync", ""]);
});

test("group headers get keys that cannot collide with job rows", () => {
  assert.notEqual(groupKey({ label: "a" }), "a\u0000job");
  assert.notEqual(groupKey({ label: "a" }), groupKey({ label: "b" }));
});

test("hostHref encodes the host name", () => {
  assert.equal(hostHref("P3 Tiny/1"), "/agents?host=P3%20Tiny%2F1");
});

test("typeSummary lists job types by count, then name", () => {
  assert.equal(typeSummary({ rsync: 2, restic: 4 }), "4 restic · 2 rsync");
  assert.equal(typeSummary({ rsync: 1, restic: 1 }), "1 restic · 1 rsync");
  assert.equal(typeSummary({}), "");
  assert.equal(typeSummary(undefined), "");
});

test("anchorId makes an id-safe anchor from a host name", () => {
  assert.equal(anchorId("P3 Tiny"), "host-p3-tiny");
  assert.equal(anchorId("###"), "host-x");
});

test("singlePointRange gives a lone run a window and leaves real spans to the chart", () => {
  const day = 86400;
  assert.deepEqual(singlePointRange([1000]), { min: 1000 - day / 2, max: 1000 + day / 2 });
  assert.deepEqual(singlePointRange([1000, 1030]), { min: 1015 - day / 2, max: 1015 + day / 2 });
  assert.deepEqual(singlePointRange([1000, 1180]), { min: undefined, max: undefined });
  assert.deepEqual(singlePointRange([]), { min: undefined, max: undefined });
  assert.deepEqual(singlePointRange([5], 60, 600), { min: -295, max: 305 });
});

test("updateText names the newest release only when the agent is behind", () => {
  assert.equal(updateText({ available: true, installed: "0.1.0", latest: "v0.2.0" }), "update v0.2.0 available");
  assert.equal(updateText({ available: false, latest: "v0.2.0" }), null);
  assert.equal(updateText(null), null);
  assert.equal(updateText(undefined), null);
});

test("sortJobs orders by the column and breaks ties by host, then job, then agent in either direction", () => {
  const row = (agent, host, job_name, last_started_at) => ({ agent, host, job_name, last_started_at });
  const rows = [row("b", "h1", "x", 5), row("a", "h2", "y", 5), row("a", "h2", "x", 5), row("a", "h1", "z", 9)];
  const names = (list) => list.map((r) => `${r.agent}/${r.host}/${r.job_name}`);
  assert.deepEqual(names(sortJobs([...rows], "last", "desc")), ["a/h1/z", "b/h1/x", "a/h2/x", "a/h2/y"]);
  assert.deepEqual(names(sortJobs([...rows], "last", "asc")), ["b/h1/x", "a/h2/x", "a/h2/y", "a/h1/z"]);
  assert.deepEqual(names(sortJobs([...rows], "host", "asc")), ["b/h1/x", "a/h1/z", "a/h2/x", "a/h2/y"]);
  assert.deepEqual(names(sortJobs([...rows], "host", "desc")), ["a/h2/y", "a/h2/x", "a/h1/z", "b/h1/x"]);
  assert.deepEqual(names(sortJobs([...rows], "job", "asc")), ["b/h1/x", "a/h2/x", "a/h2/y", "a/h1/z"]);
  assert.deepEqual(names(sortJobs([...rows], "unknown", "desc")), names(sortJobs([...rows], "last", "desc")));
});
