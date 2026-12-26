"use strict";
const {test} = require("node:test");
const assert = require("node:assert/strict");
const page = require("../docs/status.js");
// Keep these short-window examples independent of the production four-hour cadence.
const settings = {...require("../targets.json").settings,
  expected_interval_seconds: 300, delayed_after_seconds: 600, stale_after_seconds: 1200};
const now = Date.parse("2026-09-19T12:00:00Z");
const iso = value => new Date(value).toISOString();
const sample = (time, up, ok = up) => ({ts: iso(time), results: {Example: {confirmed_up: up, ok,
  detail: ok ? "OK" : "Response failed semantic assertion", status_code: 200, latency_ms: 42}}});
test("freshness boundary values, missing and future observations", () => {
  for (const [seconds, expected] of [[0, "fresh"], [600, "fresh"], [601, "delayed"],
    [1200, "delayed"], [1201, "stale"]]) {
    assert.equal(page.freshness(iso(now - seconds * 1000), settings, now), expected);
  }
  assert.equal(page.freshness(null, settings, now), "unknown");
  assert.equal(page.freshness("broken", settings, now), "unknown");
  assert.equal(page.freshness(iso(now + 1000), settings, now), "unknown");
});
test("missing schedules reduce coverage; availability is explicitly observed", () => {
  const complete = [9, 8, 7, 6, 5, 4, 3, 2, 1, 0].map(i => sample(now - i * 300000, true));
  let result = page.availability(complete, "Example", 3000000, settings, now);
  assert.equal(result.coverage, 1);
  assert.equal(result.percent, 100);
  assert.equal(result.observedDays, 1);
  assert.equal(result.expectedDays, 1);
  result = page.availability(complete.slice(-2), "Example", 3000000, settings, now);
  assert.equal(result.coverage, 0.2);
  assert.equal(result.percent, 100);
  result = page.availability([...complete.slice(-2), ...Array(20).fill(complete.at(-1))], "Example", 3000000, settings, now);
  assert.equal(result.observed, 2);
  complete[0].results.Example.ok = false; // a debounced failure still isn't an observed success
  result = page.availability(complete, "Example", 3000000, settings, now);
  assert.equal(result.percent, 90);
  assert.equal(page.availability(complete.slice(1), "Example", 3000000, settings, now).coverage, 0.9);
  assert.equal(page.availability([], "Example", 3000000, settings, now).percent, null);
  const week = [0, 1, 2, 3, 4, 5, 6].map(day => sample(now - (6 - day) * 86400000 - 1000, true));
  result = page.availability(week, "Example", 7 * 86400000, {...settings, expected_interval_seconds: 14400}, now);
  assert.equal(result.observedDays, 7);
  assert.equal(result.expectedDays, 7);
  assert.equal(result.percent, 100);
  assert.ok(result.coverage < 0.2);
});
test("single raw failure is not an incident; confirmed down starts immediately and recovery closes", () => {
  const history = [sample(now, true), sample(now + 300000, true, false), sample(now + 600000, false),
    sample(now + 900000, false), sample(now + 1200000, true)];
  assert.equal(page.incidentsFor(history.slice(0, 2), "Example").length, 0);
  assert.equal(page.incidentsFor(history.slice(0, 3), "Example").length, 1);
  const incidents = page.incidentsFor(history, "Example");
  assert.equal(incidents.length, 1);
  assert.equal(incidents[0].firstObserved, now + 300000);
  assert.equal(incidents[0].end - incidents[0].start, 600000);
  assert.equal(incidents[0].ongoing, false);
});
test("retained boundary preserves incident start; gaps never manufacture outages", () => {
  const history = [sample(now, false), sample(now + 3600000, true)];
  history[0].results.Example.incident_started_utc = iso(now - 86400000);
  history[0].boundary_anchor = true;
  const incident = page.incidentsFor(history, "Example")[0];
  assert.equal(incident.start, now - 86400000);
  assert.equal(incident.end, now + 3600000);
  history[0].results.Example.confirmed_up = true;
  assert.equal(page.incidentsFor(history, "Example").length, 0);
  assert.ok(page.gapsFor(history, "Example", settings, now + 3600000).length);
  delete history[0].results.Example.confirmed_up;
  assert.equal(page.incidentsFor(history, "Example").length, 0);
});
test("Tehran legacy timestamps parse as UTC instants", () => {
  assert.equal(+page.parseTs("2026-09-19 15:30 IRST"), now);
  assert.equal(+page.parseTs("2026-09-19 12:00 UTC"), now);
});
function documentStub() {
  const elements = {};
  global.document = {
    activeElement: null,
    getElementById(id) { return elements[id] ||= {textContent: "", innerHTML: "", hidden: false}; },
    querySelectorAll() { return []; }
  };
  return elements;
}
test("render never calls stale, missing, or mismatched cycles healthy", () => {
  const elements = documentStub();
  const history = [sample(now - 1201000, true)];
  const state = {_meta: {last_run_utc: history[0].ts, latest_observation_utc: history[0].ts,
    config: {settings, targets: [{name: "Example"}]}}, Example: {}};
  page.render(history, state, now);
  assert.match(elements.summary.textContent, /Monitoring data is stale/);
  assert.doesNotMatch(elements.summary.textContent, /operational/);
  assert.match(elements.targets.innerHTML, /Previously available/);
  assert.doesNotMatch(elements.targets.innerHTML, /service-card ok/);
  page.render([], state, now);
  assert.match(elements.summary.textContent, /unavailable/);
  state._meta.last_run_utc = iso(now);
  state._meta.latest_observation_utc = iso(now);
  page.render(history, state, now);
  assert.match(elements.summary.textContent, /unavailable/);
  history[0].ts = iso(now);
  page.render(history, state, now);
  assert.match(elements.summary.textContent, /All services healthy/);
  delete history[0].results.Example;
  page.render(history, state, now);
  assert.match(elements.summary.textContent, /incomplete/);
});
test("remote names, details, URLs and certificate metadata are escaped", () => {
  const elements = documentStub();
  const attack = '<img src=x onerror="alert(1)">';
  const history = [{ts: iso(now), results: {[attack]: {ok: true, confirmed_up: true, detail: attack, final_url: attack}}}];
  const state = {_meta: {last_run_utc: iso(now), latest_observation_utc: iso(now),
    config: {settings, targets: [{name: attack}]}}, [attack]: {cert_days_left: 5, cert_issuer: attack}};
  page.render(history, state, now);
  assert.doesNotMatch(elements.targets.innerHTML, /<img/);
  assert.match(elements.targets.innerHTML, /&lt;img/);
  assert.doesNotMatch(elements["attention-list"].innerHTML, /<img/);
  assert.equal(page.esc("'&\"<>"), "&#39;&amp;&quot;&lt;&gt;");
});
test("service states distinguish confirmed outage, pending, healthy, stale, and missing", () => {
  assert.deepEqual(page.tileStatus({confirmed_up: false, ok: false}, "fresh"),
    {tone: "bad", text: "Confirmed outage", group: "attention"});
  assert.deepEqual(page.tileStatus({confirmed_up: true, ok: false}, "fresh"),
    {tone: "warn", text: "Pending failure", group: "attention"});
  assert.deepEqual(page.tileStatus({confirmed_up: true, ok: true}, "delayed"),
    {tone: "unknown", text: "Previously available", group: "unknown"});
  assert.equal(page.tileStatus({confirmed_up: true, ok: true}, "fresh").group, "healthy");
  assert.equal(page.tileStatus({confirmed_up: false}, "stale").tone, "unknown");
  assert.equal(page.tileStatus(undefined, "fresh").tone, "unknown");
});
test("hourly history never fills missing checks with green or hides failed checks", () => {
  const history = Array.from({length: 288}, (_, i) => sample(now - (287 - i) * 300000, true));
  assert.ok(page.hourlyHealth(history, ["Example"], settings, now).every(h => h.tone === "ok"));
  assert.ok(page.hourlyHealth(history.slice(-2), ["Example"], settings, now).every(h => h.tone === "unknown"));
  assert.ok(page.hourlyHealth(history, ["Example", "Missing"], settings, now).every(h => h.tone === "unknown"));
  history.at(-1).results.Example.ok = false;
  assert.equal(page.hourlyHealth(history.slice(-1), ["Example"], settings, now).at(-1).tone, "warn");
  const future = sample(now + 300000, false);
  const anchor = {...sample(now, false), boundary_anchor: true};
  assert.equal(page.hourlyHealth([future, anchor], ["Example"], settings, now).at(-1).tone, "unknown");
});
test("unknown cycles clear all prior data and do not leave a healthy history summary", () => {
  const elements = documentStub();
  const history = [sample(now, true)];
  const state = {_meta: {last_run_utc: iso(now), latest_observation_utc: iso(now), config: {settings, targets: [{name: "Example"}]}}};
  page.render(history, state, now);
  assert.match(elements.summary.textContent, /All services healthy/);
  page.showUnavailable();
  assert.match(elements.summary.textContent, /unavailable/);
  assert.doesNotMatch(elements.targets.innerHTML, /Operational/);
  assert.equal(elements.timeline.innerHTML, "");
  assert.match(elements["attention-list"].innerHTML, /unavailable/);
  assert.match(elements["history-summary"].innerHTML, /unavailable/);
  assert.match(elements.updated.textContent, /Waiting/);
});
test("search matches service names and hostnames and composes with status filters", () => {
  const items = [
    {name: "Landing", label: "Website", hostname: "mahansco.ir", group: "healthy"},
    {name: "App health API", label: "App API", hostname: "api.mahansco.ir", group: "attention"},
    {name: "Unknown", label: "Legacy", hostname: "old.example", group: "unknown"}
  ];
  assert.deepEqual(page.filterServices(items, "API", "all").map(item => item.name), ["App health API"]);
  assert.deepEqual(page.filterServices(items, "mahansco.ir", "attention").map(item => item.name), ["App health API"]);
  assert.equal(page.filterServices(items, "missing", "all").length, 0);
  assert.equal(page.filterServices(items, "", "all").length, 3);
});
test("weekly summary reports day coverage and escapes observations", () => {
  const report = page.weeklyHtml({latest: {schema_version: 1, window_start_utc: iso(now - 7 * 86400000),
    window_end_utc: iso(now), health: "HEALTHY", availability_percent: 100, coverage_percent: 100,
    observed_days: 7, expected_days: 7, observed_samples: 22, observed_checks: 132,
    median_ms: 120, p95_ms: 240, latency_samples: 132, incident_count: 0, longest_incident_seconds: 0,
    missing_slots: 120, observed_slots: 132, expected_slots: 252, observations: ["Missing <checks>"]}});
  assert.match(report.metrics, /100\.00% observed/);
  assert.match(report.metrics, /7\/7 days monitored/);
  assert.match(report.metrics, /22 samples · 132 endpoint checks/);
  assert.match(report.metrics, /HTTP median \/ p95/);
  assert.match(report.observations, /Missing &lt;checks&gt;/);
  assert.equal(page.weeklyHtml({latest: null}), null);
});
test("weekly summary labels insufficient legacy coverage clearly", () => {
  const report = page.weeklyHtml({latest: {schema_version: 1, window_start_utc: iso(now - 7 * 86400000),
    window_end_utc: iso(now), health: "PARTIAL DATA", availability_percent: null, coverage_percent: 50,
    median_ms: 120, p95_ms: 240, latency_samples: 12, incident_count: 0, longest_incident_seconds: 0,
    missing_slots: 6, observed_slots: 6, expected_slots: 12, observations: []}});
  assert.match(report.metrics, /Insufficient data/);
  assert.match(report.metrics, /6\/12/);
});
test("monthly summary shows renewals, urgency and escapes renewal notes", () => {
  const report = page.monthlyHtml({latest: {schema_version: 1, month: "December 2026",
    window_start_utc: iso(now - 31 * 86400000), window_end_utc: iso(now), health: "HEALTHY",
    availability_percent: 100, observed_days: 31, expected_days: 31, median_ms: 120, p95_ms: 240,
    latency_samples: 310, incident_count: 0, longest_incident_seconds: 0, expired_count: 0,
    due_soon_count: 1, unknown_expiry_count: 1,
    renewals: [{kind: "tls", label: "example.com +2", days_left: 51, expires_on: "2027-02-21"},
      {kind: "domain", name: "mahansco.ir", days_left: null, note: "not published <check>"}],
    renewal_issues: ["TLS inspection <warning>"], observations: ["All good"]}});
  assert.match(report.metrics, /100\.00% observed/);
  assert.match(report.metrics, /31\/31 days monitored/);
  assert.match(report.metrics, /1 due/);
  assert.match(report.metrics, /1 unknown expiry/);
  assert.match(report.renewals, /TLS · example.com \+2 · 51d left · 2027-02-21/);
  assert.match(report.renewals, /not published &lt;check&gt;/);
  assert.match(report.observations, /TLS inspection &lt;warning&gt;/);
  assert.equal(page.monthlyHtml({latest: null}), null);
});
test("failed fetch schedules an automatic retry and a successful retry restores service status", async () => {
  const elements = documentStub();
  const original = {fetch: global.fetch, setTimeout: global.setTimeout, clearTimeout: global.clearTimeout,
    setInterval: global.setInterval, clearInterval: global.clearInterval};
  let retry, seconds;
  global.setTimeout = (callback, delay) => { retry = callback; seconds = delay; return 1; };
  global.clearTimeout = () => {};
  global.setInterval = () => 1;
  global.clearInterval = () => {};
  try {
    global.fetch = async () => { throw new Error("offline"); };
    await page.loadPage();
    assert.match(elements.summary.textContent, /unavailable/);
    assert.equal(seconds, 60000);
    assert.equal(retry, page.loadPage);
    const time = Date.now();
    const history = [sample(time, true)];
    const state = {_meta: {last_run_utc: iso(time), latest_observation_utc: iso(time), config: {settings, targets: [{name: "Example"}]}}};
    global.fetch = async path => ({ok: true, json: async () => path.startsWith("history") ? history : state});
    await retry();
    assert.match(elements.summary.textContent, /All services healthy/);
  } finally {
    Object.assign(global, original);
    delete global.statusClock;
    delete global.statusRefresh;
  }
});
