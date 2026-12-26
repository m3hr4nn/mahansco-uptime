#!/usr/bin/env python3
"""Generate and optionally deliver the Wednesday operations report."""

import argparse
import datetime
import html
import math
import os
import statistics

import monitor


DASHBOARD_URL = "https://m3hr4nn.github.io/mahansco-uptime/"
WEEK = datetime.timedelta(days=7)
EXPECTED_DAYS = 7
# GitHub Actions schedules are best effort. Production regularly records 1-4
# observations per day instead of every configured four-hour slot, so weekly
# decisions use day-level coverage (at least four monitored 24-hour periods)
# rather than requiring an unattainable percentage of theoretical slots.
MINIMUM_MONITORED_DAYS = 4


def report_boundary(now):
    """Latest Wednesday 09:00 Asia/Tehran boundary at or before now."""
    local = now.astimezone(monitor.TEHRAN)
    boundary = local.replace(hour=9, minute=0, second=0, microsecond=0)
    boundary -= datetime.timedelta(days=(boundary.weekday() - 2) % 7)
    if boundary > local:
        boundary -= WEEK
    return boundary.astimezone(datetime.timezone.utc)


def percentile(values, fraction):
    """Nearest-rank percentile; never average already-aggregated percentiles."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(fraction * len(ordered)) - 1)]


def _window(history, names, settings, start, end, minimum_days=MINIMUM_MONITORED_DAYS):
    interval = settings["expected_interval_seconds"]
    expected_per_target = math.ceil((end - start).total_seconds() / interval)
    expected_days = max(1, math.ceil((end - start).total_seconds() / 86400))
    slots = {name: {} for name in names}
    latencies = []
    endpoints = {name: {"latencies": [], "failures": 0, "samples": 0,
                        "measurement_ids": set(), "days": set()} for name in names}
    observed_days = set()
    observed_samples = 0
    observed_checks = 0
    latest = None
    for sample in history:
        stamp = monitor.parse_timestamp(sample["ts"]).astimezone(datetime.timezone.utc)
        if sample.get("boundary_anchor") or not start <= stamp < end:
            continue
        latest = stamp if latest is None or stamp > latest else latest
        elapsed = (stamp - start).total_seconds()
        slot = min(expected_per_target - 1, int(elapsed // interval))
        day = min(expected_days - 1, int(elapsed // 86400))
        sample_has_result = False
        for name in names:
            result = sample["results"].get(name)
            if not result:
                continue
            sample_has_result = True
            observed_checks += 1
            endpoints[name]["samples"] += 1
            endpoints[name]["days"].add(day)
            endpoints[name]["measurement_ids"].add(result.get("measurement_id", "legacy-v1"))
            slots[name][slot] = slots[name].get(slot, True) and result.get("ok") is True
            if result.get("ok") is False:
                endpoints[name]["failures"] += 1
            latency = result.get("latency_ms")
            if type(latency) in (int, float) and math.isfinite(latency) and latency >= 0:
                latencies.append(latency)
                endpoints[name]["latencies"].append(latency)
        if sample_has_result:
            observed_samples += 1
            observed_days.add(day)
    expected = expected_per_target * len(names)
    observed = sum(len(value) for value in slots.values())
    successful = sum(sum(value.values()) for value in slots.values())
    slot_coverage = observed / expected if expected else 0
    monitored_days = len(observed_days)
    day_coverage = monitored_days / expected_days
    sufficient_data = monitored_days >= max(1, minimum_days) and observed_samples > 0
    measurement_consistent = all(len(endpoint["measurement_ids"]) <= 1 for endpoint in endpoints.values())
    availability = (successful / observed * 100
                    if observed and sufficient_data and measurement_consistent else None)
    for name, endpoint in endpoints.items():
        endpoint_slots = slots[name]
        endpoint["observed_slots"] = len(endpoint_slots)
        endpoint["missing_slots"] = expected_per_target - len(endpoint_slots)
        endpoint["observed_days"] = len(endpoint.pop("days"))
        endpoint["median_ms"] = statistics.median(endpoint["latencies"]) if endpoint["latencies"] else None
        endpoint["p95_ms"] = percentile(endpoint["latencies"], .95)
        endpoint["latency_samples"] = len(endpoint.pop("latencies"))
        endpoint["measurement_ids"] = sorted(endpoint["measurement_ids"])
    return {"expected_slots": expected, "observed_slots": observed, "successful_slots": successful,
            "missing_slots": expected - observed, "slot_coverage": slot_coverage,
            "observed_days": monitored_days, "expected_days": expected_days, "day_coverage": day_coverage,
            "observed_samples": observed_samples, "observed_checks": observed_checks,
            "sufficient_data": sufficient_data, "availability_percent": availability,
            "median_ms": statistics.median(latencies) if latencies else None,
            "p95_ms": percentile(latencies, .95), "latency_samples": len(latencies),
            "measurement_consistent": measurement_consistent,
            "latest_observation_utc": latest.isoformat() if latest else None, "endpoints": endpoints}


def _incident_stats(history, names, start, end):
    incidents = []
    for name in names:
        active = None
        for sample in history:
            stamp = monitor.parse_timestamp(sample["ts"]).astimezone(datetime.timezone.utc)
            if stamp >= end:
                break
            result = sample["results"].get(name)
            if not result or type(result.get("confirmed_up")) is not bool:
                continue
            if result["confirmed_up"] is False:
                incident_start = monitor.parse_timestamp(result.get("incident_started_utc", sample["ts"])).astimezone(datetime.timezone.utc)
                if active is None:
                    active = {"name": name, "start": incident_start, "last": stamp}
                active["last"] = stamp
            elif active:
                incidents.append({**active, "end": stamp, "ongoing": False})
                active = None
        if active:
            incidents.append({**active, "end": active["last"], "ongoing": True})
    overlaps = []
    for incident in incidents:
        clipped_start, clipped_end = max(start, incident["start"]), min(end, incident["end"])
        if clipped_end >= clipped_start and incident["end"] >= start and incident["start"] < end:
            overlaps.append({**incident, "seconds": max(0, int((clipped_end - clipped_start).total_seconds()))})
    longest = max(overlaps, key=lambda item: item["seconds"], default=None)
    return {"count": len(overlaps), "downtime_seconds": sum(item["seconds"] for item in overlaps),
            "longest_seconds": longest["seconds"] if longest else 0,
            "longest_endpoint": longest["name"] if longest else None}


def _change(current, previous):
    if current is None or previous in (None, 0):
        return None
    return (current - previous) / previous * 100


def generate_summary(history, state, boundary):
    config = state["_meta"]["config"]
    settings = config["settings"]
    names = [target["name"] for target in config["targets"]]
    start, previous_start = boundary - WEEK, boundary - 2 * WEEK
    current = _window(history, names, settings, start, boundary)
    previous = _window(history, names, settings, previous_start, start)
    incidents = _incident_stats(history, names, start, boundary)
    same_measurements = all(current["endpoints"][name]["measurement_ids"] == previous["endpoints"][name]["measurement_ids"]
                            and len(current["endpoints"][name]["measurement_ids"]) == 1 for name in names)
    comparable = (current["measurement_consistent"] and previous["measurement_consistent"] and same_measurements and
                  current["sufficient_data"] and previous["sufficient_data"] and
                  previous["latency_samples"] > 0)
    median_change = _change(current["median_ms"], previous["median_ms"]) if comparable else None
    p95_change = _change(current["p95_ms"], previous["p95_ms"]) if comparable else None
    if comparable and (median_change is None or p95_change is None):
        comparable = False
    comparison_note = None
    if not comparable:
        if not current["measurement_consistent"] or not previous["measurement_consistent"]:
            comparison_note = "probe definition changed"
        elif not previous["sufficient_data"]:
            comparison_note = f"previous window covered {previous['observed_days']}/{previous['expected_days']} days"
        elif not current["sufficient_data"]:
            comparison_note = f"current window covered {current['observed_days']}/{current['expected_days']} days"
        elif not same_measurements:
            comparison_note = "probe definitions differ between windows"
        else:
            comparison_note = "incomparable coverage"
    for name in names:
        endpoint = current["endpoints"][name]
        prior = previous["endpoints"][name]
        endpoint["median_change_percent"] = _change(endpoint["median_ms"], prior["median_ms"]) if comparable else None
    latest = None
    for sample in history:
        stamp = monitor.parse_timestamp(sample["ts"]).astimezone(datetime.timezone.utc)
        if stamp < boundary and not sample.get("boundary_anchor"):
            latest = sample
    freshness_seconds = int((boundary - monitor.parse_timestamp(latest["ts"]).astimezone(datetime.timezone.utc)).total_seconds()) if latest else None
    latest_results = latest["results"] if latest else {}
    failed_in_window = any(value["failures"] for value in current["endpoints"].values())
    stale_boundary = latest is None or freshness_seconds > settings["stale_after_seconds"]
    if stale_boundary:
        health = "UNKNOWN"
    elif any(latest_results.get(name, {}).get("confirmed_up") is False for name in names):
        health = "OUTAGE"
    elif (failed_in_window or incidents["count"] > 0
          or any(latest_results.get(name, {}).get("ok") is False for name in names)):
        health = "DEGRADED"
    elif not current["sufficient_data"] or not current["measurement_consistent"]:
        health = "PARTIAL DATA"
    else:
        health = "HEALTHY"
    observations = []
    if not current["sufficient_data"]:
        observations.append(f"Monitoring covered {current['observed_days']}/{current['expected_days']} days with "
                            f"{current['observed_checks']} endpoint checks; availability is insufficient, not downtime.")
    elif current["observed_days"] < current["expected_days"]:
        observations.append(f"Monitoring covered {current['observed_days']}/{current['expected_days']} days; "
                            f"availability reflects recorded checks only.")
    if not current["measurement_consistent"]:
        observations.append("A probe definition changed within the window; availability and comparison are withheld.")
    failing = sorted(((name, value["failures"]) for name, value in current["endpoints"].items() if value["failures"]),
                     key=lambda item: item[1], reverse=True)
    if failing:
        if len(failing) == 1:
            observations.append(f"{failing[0][0]} had {failing[0][1]} failed checks; review the assertion and response evidence.")
        else:
            observations.append(f"{len(failing)} endpoints recorded failed checks; most: {failing[0][0]} ({failing[0][1]}).")
    elif current["sufficient_data"] and current["observed_checks"]:
        observations.append(f"All {current['observed_checks']} recorded endpoint checks passed; no confirmed downtime.")
    slow = sorted(((name, value["median_change_percent"]) for name, value in current["endpoints"].items()
                   if value["median_change_percent"] is not None and value["median_change_percent"] >= 10),
                  key=lambda item: item[1], reverse=True)
    if slow:
        observations.append(f"{slow[0][0]} median HTTP total increased {slow[0][1]:.0f}% week over week.")
    if stale_boundary:
        observations.append("No observation within the stale threshold before the boundary; verify the Actions schedule.")
    return {"schema_version": 1, "boundary_utc": boundary.isoformat(), "timezone": "Asia/Tehran (UTC+03:30)",
            "window_start_utc": start.isoformat(), "window_end_utc": boundary.isoformat(), "health": health,
            "availability_percent": current["availability_percent"],
            "coverage_percent": current["day_coverage"] * 100,
            "observed_days": current["observed_days"], "expected_days": current["expected_days"],
            "observed_samples": current["observed_samples"], "observed_checks": current["observed_checks"],
            "slot_coverage_percent": current["slot_coverage"] * 100,
            "observed_slots": current["observed_slots"], "expected_slots": current["expected_slots"],
            "missing_slots": current["missing_slots"], "confirmed_downtime_seconds": incidents["downtime_seconds"],
            "incident_count": incidents["count"], "longest_incident_seconds": incidents["longest_seconds"],
            "longest_incident_endpoint": incidents["longest_endpoint"], "median_ms": current["median_ms"],
            "p95_ms": current["p95_ms"], "latency_samples": current["latency_samples"],
            "median_change_percent": median_change if comparable else None,
            "p95_change_percent": p95_change if comparable else None,
            "comparison_available": comparable, "comparison_note": comparison_note,
            "sufficient_data": current["sufficient_data"], "stale": stale_boundary,
            "latest_observation_utc": current["latest_observation_utc"],
            "measurement_consistent": current["measurement_consistent"],
            "freshness_seconds": freshness_seconds, "endpoints": current["endpoints"], "observations": observations[:4]}


def _duration(seconds):
    if seconds < 3600:
        return f"{round(seconds / 60)}m"
    return f"{seconds / 3600:.1f}h"


def _latency(value):
    if value is None:
        return "n/a"
    return f"{value / 1000:.2f}s" if value >= 1000 else f"{round(value)}ms"


def _window_label(start, end):
    if start.year == end.year:
        return f"{start:%d %b} → {end:%d %b %Y}"
    return f"{start:%d %b %Y} → {end:%d %b %Y}"


def format_report(summary, test=False):
    esc = lambda value: html.escape(str(value), quote=True)
    start = monitor.parse_timestamp(summary["window_start_utc"]).astimezone(monitor.TEHRAN)
    end = monitor.parse_timestamp(summary["window_end_utc"]).astimezone(monitor.TEHRAN)
    icons = {"HEALTHY": "🟢", "DEGRADED": "🟡", "OUTAGE": "🔴",
             "PARTIAL DATA": "🟠", "UNKNOWN": "⚪"}
    status = summary["health"]
    availability = (f"{summary['availability_percent']:.2f}% observed"
                    if summary["availability_percent"] is not None else "availability n/a")
    if summary["comparison_available"]:
        comparison = (f"median {summary['median_change_percent']:+.0f}% · "
                      f"p95 {summary['p95_change_percent']:+.0f}%")
    else:
        comparison = f"n/a ({esc(summary.get('comparison_note') or 'partial/incomparable coverage')})"
    if summary["median_ms"] is not None:
        latency = (f"median <code>{_latency(summary['median_ms'])}</code> · "
                   f"p95 <code>{_latency(summary['p95_ms'])}</code> · n={summary['latency_samples']}")
    else:
        latency = "unavailable"
    incidents = summary["incident_count"]
    if incidents:
        incident_line = (f"🚨 <b>{incidents}</b> incident{'s' if incidents != 1 else ''} · "
                         f"{_duration(summary['confirmed_downtime_seconds'])} downtime · "
                         f"max {_duration(summary['longest_incident_seconds'])}")
    else:
        incident_line = "🛡️ <b>0</b> incidents · 0m downtime"

    def order(item):
        change_value = item[1]["median_change_percent"]
        return item[1]["failures"], change_value if change_value is not None else float("-inf")
    ranked = sorted(summary["endpoints"].items(), key=order, reverse=True)
    notable = []
    for name, value in ranked:
        if value["failures"]:
            count = value["failures"]
            notable.append(f"• {esc(name)} · ❌ {count} failed check{'s' if count != 1 else ''}")
        elif value["median_change_percent"] is not None and value["median_change_percent"] >= 10:
            notable.append(f"• {esc(name)} · ▲ +{value['median_change_percent']:.0f}% median")
        if len(notable) == 3:
            break
    if notable:
        watchlist = "<blockquote>🔥 <b>Watchlist</b>\n" + "\n".join(notable) + "</blockquote>"
    elif summary.get("sufficient_data", True):
        watchlist = "<blockquote>✅ <b>All clear</b> — no failed checks or ≥10% slowdowns</blockquote>"
    else:
        watchlist = "<blockquote>⚠️ <b>Limited data</b> — no failed checks recorded</blockquote>"

    notes = []
    if summary.get("stale"):
        notes.append("⚠️ <i>Latest observation is stale at the boundary.</i>")
    if not summary.get("measurement_consistent", True):
        notes.append("⚠️ <i>Probe definition changed — availability and comparison withheld.</i>")
    if not summary.get("sufficient_data", True):
        notes.append(f"⚠️ <i>Limited coverage: {summary['observed_days']}/{summary['expected_days']} days monitored.</i>")

    prefix = "🧪 <b>TEST · Weekly Ops</b> · <i>Mahansco</i>" if test else "📊 <b>Weekly Ops</b> · <i>Mahansco</i>"
    lines = [prefix,
             f"🗓 <i>{_window_label(start, end)} · Tehran</i>", "",
             f"{icons.get(status, '⚪')} <b>{esc(status)}</b> · <b>{availability}</b>",
             f"📡 {summary['observed_days']}/{summary['expected_days']} days · "
             f"{summary['observed_samples']} runs · {summary['observed_checks']} checks",
             incident_line,
             f"⚡ {latency}",
             f"📊 WoW: {comparison}", "",
             watchlist]
    if notes:
        lines.extend(["", *notes])
    lines.extend(["", f'🔗 <a href="{DASHBOARD_URL}">Open live dashboard</a>'])
    text = "\n".join(lines)
    if len(text) > 4096:
        raise ValueError("weekly report exceeds Telegram's 4096-character limit")
    return text


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--send", action="store_true", help="send once and persist its report window")
    action.add_argument("--test-send", action="store_true", help="send one clearly labeled test without advancing the window")
    parser.add_argument("--resend", action="store_true", help="allow a controlled repeat of an already-sent window")
    parser.add_argument("--at", help="generate for the latest boundary at this ISO timestamp")
    args = parser.parse_args(argv)
    if args.resend and not args.send:
        parser.error("--resend requires --send")
    now = monitor.parse_timestamp(args.at) if args.at else monitor.utcnow()
    boundary = report_boundary(now)
    history = monitor.load_json(monitor.HISTORY_PATH, [])
    state = monitor.load_json(monitor.STATE_PATH, {})
    rollup = monitor.load_json(monitor.ROLLUP_PATH, {})
    monitor.validate_data(state, history, rollup)
    summary = generate_summary(history, state, boundary)
    report = format_report(summary, test=args.test_send)
    print(report)
    if not (args.send or args.test_send):
        return 0
    tracking_path = os.path.join(os.path.dirname(monitor.STATE_PATH), "weekly_report.json")
    tracking = monitor.load_json(tracking_path, {"schema_version": 1, "last_sent_boundary_utc": None, "latest": None})
    if args.send and not args.resend and tracking.get("last_sent_boundary_utc") == boundary.isoformat():
        print("Weekly report already sent for this boundary; skipping duplicate.")
        return 0
    if not monitor.telegram(report):
        print("Weekly report delivery failed; report window was not advanced.")
        return 1
    if args.send:
        same_window = tracking.get("last_sent_boundary_utc") == boundary.isoformat()
        tracking.update({"schema_version": 1, "last_sent_boundary_utc": boundary.isoformat(),
                         "last_delivery_utc": monitor.utcnow().isoformat(),
                         "delivery_count": tracking.get("delivery_count", 0) + 1 if same_window else 1,
                         "latest": summary})
        monitor.dump_json_atomic(tracking_path, tracking)
    print("Weekly report accepted by Telegram API." if not args.test_send else "Weekly report TEST accepted by Telegram API.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
