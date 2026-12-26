#!/usr/bin/env python3
"""Generate and optionally deliver the monthly operations and renewals report."""

import argparse
import datetime
import html
import ipaddress
import json
import math
import os
import re
import socket
import urllib.error
import urllib.parse
import urllib.request

import monitor
import weekly_report


DASHBOARD_URL = "https://m3hr4nn.github.io/mahansco-uptime/"
SUBSCRIPTIONS_PATH = os.path.join(monitor.ROOT, "subscriptions.json")
RENEWAL_ALERT_DAYS = 30


def report_boundary(now):
    """Latest first-of-month 09:00 Asia/Tehran boundary at or before now."""
    local = now.astimezone(monitor.TEHRAN)
    boundary = local.replace(day=1, hour=9, minute=0, second=0, microsecond=0)
    if boundary > local:
        boundary = (boundary - datetime.timedelta(days=1)).replace(day=1)
    return boundary.astimezone(datetime.timezone.utc)


def previous_boundary(boundary):
    local = boundary.astimezone(monitor.TEHRAN)
    previous_last = local.replace(day=1) - datetime.timedelta(days=1)
    previous_first = previous_last.replace(day=1, hour=9, minute=0, second=0, microsecond=0)
    return previous_first.astimezone(datetime.timezone.utc)


def minimum_monitored_days(start, end):
    expected_days = max(1, math.ceil((end - start).total_seconds() / 86400))
    return max(4, math.ceil(expected_days / 2))


def parse_date(value):
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    match = re.match(r"^(\d{4})-(\d{2})-(\d{2})", text)
    if match:
        try:
            return datetime.date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except ValueError:
            return None
    for fmt in ("%d-%b-%Y", "%d.%m.%Y", "%Y.%m.%d", "%d/%m/%Y", "%Y/%m/%d", "%Y%m%d"):
        try:
            return datetime.datetime.strptime(text[:32].strip(), fmt).date()
        except ValueError:
            continue
    return None


def registrable_domain(hostname):
    host = (hostname or "").strip().lower().rstrip(".")
    if not host:
        return None
    labels = host.split(".")
    if len(labels) < 2:
        return None
    second_level = {"co.uk", "org.uk", "ac.uk", "gov.uk", "com.au", "net.au", "org.au",
                    "co.jp", "ne.jp", "com.cn", "com.br", "co.ir", "ac.ir", "gov.ir",
                    "id.ir", "sch.ir", "com.tr", "co.nz", "co.za"}
    if len(labels) >= 3 and ".".join(labels[-2:]) in second_level:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def target_domains(config):
    domains = set()
    for target in config.get("targets", []):
        hostname = target.get("hostname")
        if not hostname:
            hostname = urllib.parse.urlsplit(target.get("url", "")).hostname
        if not hostname:
            continue
        try:
            ipaddress.ip_address(hostname)
            continue
        except ValueError:
            pass
        domain = registrable_domain(hostname)
        if domain:
            domains.add(domain)
    return sorted(domains)


def _get_json(url, timeout):
    request = urllib.request.Request(url, headers={
        "Accept": "application/rdap+json",
        "User-Agent": "mahansco-uptime/2.0",
    })
    with urllib.request.urlopen(request, timeout=timeout) as response:
        if response.getcode() != 200:
            raise ValueError("RDAP HTTP error")
        return json.loads(response.read(200_000).decode("utf-8", "ignore"))


def rdap_expiry(domain, timeout=10):
    document = _get_json(f"https://rdap.org/domain/{urllib.parse.quote(domain)}", timeout)
    if not isinstance(document, dict):
        return None
    for event in document.get("events", []) or []:
        if not isinstance(event, dict):
            continue
        action = str(event.get("eventAction", "")).strip().lower()
        if action in ("expiration", "expiry", "expires"):
            expiry = parse_date(event.get("eventDate"))
            if expiry:
                return {"expires_on": expiry.isoformat(), "source": "rdap"}
    return None


def _whois_query(server, query, timeout):
    if not re.fullmatch(r"[A-Za-z0-9.-]+", server or ""):
        raise ValueError("Invalid WHOIS server")
    with socket.create_connection((server, 43), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall((query + "\r\n").encode("ascii", "ignore"))
        chunks = []
        total = 0
        while total < 65536:
            chunk = sock.recv(4096)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
    return b"".join(chunks).decode("utf-8", "replace")


def _whois_server(domain, timeout):
    tld = domain.rsplit(".", 1)[-1].lower()
    known = {"ir": "whois.nic.ir", "com": "whois.verisign-grs.com",
             "net": "whois.verisign-grs.com", "org": "whois.pir.org"}
    if tld in known:
        return known[tld]
    text = _whois_query("whois.iana.org", tld, timeout)
    match = re.search(r"(?im)^whois:\s*(\S+)", text)
    if not match:
        raise ValueError("WHOIS server not found")
    return match.group(1).strip()


def whois_expiry(domain, timeout=10):
    server = _whois_server(domain, timeout)
    text = _whois_query(server, domain, timeout)
    patterns = (
        r"(?im)^\s*(?:Registry Expiry Date|Registrar Registration Expiration Date|"
        r"Expiration Date|Expiration Time|Expiry Date|Expires On|Expire Date|paid-till)"
        r"\s*:\s*(.+?)\s*$",
        r"(?im)^\s*expire\s*:\s*(.+?)\s*$",
    )
    for pattern in patterns:
        for match in re.finditer(pattern, text):
            expiry = parse_date(match.group(1))
            if expiry:
                return {"expires_on": expiry.isoformat(), "source": f"whois:{server}"}
    return {"expires_on": None, "source": f"whois:{server}",
            "note": "not published by registry — add to subscriptions.json"}


def domain_expiry(domain, timeout=10):
    notes = []
    try:
        result = rdap_expiry(domain, timeout)
        if result and result.get("expires_on"):
            return result
    except (urllib.error.URLError, urllib.error.HTTPError, ValueError, OSError, TimeoutError) as error:
        notes.append(f"RDAP {type(error).__name__}")
    try:
        return whois_expiry(domain, timeout)
    except (OSError, TimeoutError, ValueError) as error:
        notes.append(f"WHOIS {type(error).__name__}")
    return {"expires_on": None, "source": "unavailable",
            "note": "lookup unavailable — add to subscriptions.json"}


def load_subscriptions(path=None):
    path = path or SUBSCRIPTIONS_PATH
    try:
        data = monitor.load_json(path, {"items": []})
    except FileNotFoundError:
        return []
    if not isinstance(data, dict) or set(data) - {"items"} or not isinstance(data.get("items", []), list):
        raise ValueError("subscriptions.json must contain only an items list")
    entries = []
    allowed = {"name", "expires_on", "domain", "note", "category"}
    for index, entry in enumerate(data.get("items", [])):
        if not isinstance(entry, dict):
            raise ValueError(f"subscriptions.items[{index}] must be an object")
        if set(entry) - allowed:
            raise ValueError(f"subscriptions.items[{index}] has unsupported keys")
        name = entry.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"subscriptions.items[{index}].name must be a non-empty string")
        expires_on = entry.get("expires_on")
        if (not isinstance(expires_on, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", expires_on)
                or parse_date(expires_on) is None):
            raise ValueError(f"subscriptions.items[{index}].expires_on must be YYYY-MM-DD")
        domain = entry.get("domain")
        if domain is not None:
            if (not isinstance(domain, str) or not re.fullmatch(r"[A-Za-z0-9.-]+", domain)
                    or "." not in domain):
                raise ValueError(f"subscriptions.items[{index}].domain must be a domain name")
            domain = domain.lower().strip(".")
        for key in ("note", "category"):
            if key in entry and not isinstance(entry[key], str):
                raise ValueError(f"subscriptions.items[{index}].{key} must be a string")
        entries.append({
            "name": name.strip(),
            "expires_on": parse_date(expires_on).isoformat(),
            "domain": domain,
            "note": (entry.get("note") or "").strip(),
            "category": (entry.get("category") or "Renewal").strip() or "Renewal",
        })
    return entries


def _hosts_label(hosts):
    unique = sorted(dict.fromkeys(host for host in hosts if host), key=lambda host: (len(host), host))
    if not unique:
        return "endpoints"
    if len(unique) <= 2:
        return ", ".join(unique)
    return f"{unique[0]} +{len(unique) - 1}"


def collect_renewals(state, config, subscriptions, reference_date, domain_lookup=None):
    lookup = domain_lookup or domain_expiry
    items = []
    issues = []
    groups = {}
    for target in config.get("targets", []):
        name = target["name"]
        hostname = target.get("hostname") or urllib.parse.urlsplit(target.get("url", "")).hostname or name
        target_state = state.get(name) if isinstance(state.get(name), dict) else {}
        if target_state.get("cert_failure_streak", 0) > 0:
            issues.append(f"TLS inspection unavailable for {name}")
        expiry = parse_date(target_state.get("cert_not_after"))
        if expiry is None:
            continue
        issuer = target_state.get("cert_issuer") or "unknown"
        key = (expiry.isoformat(), issuer)
        group = groups.setdefault(key, {
            "kind": "tls", "name": "TLS", "expires_on": expiry.isoformat(),
            "days_left": (expiry - reference_date).days, "issuer": issuer,
            "hosts": [], "source": "state",
        })
        group["hosts"].append(hostname)
    for group in groups.values():
        group["hosts"] = sorted(dict.fromkeys(group["hosts"]))
        group["label"] = _hosts_label(group["hosts"])
        items.append(group)

    manual_domains = {}
    for entry in subscriptions or []:
        expiry = parse_date(entry.get("expires_on"))
        if expiry is None:
            continue
        if entry.get("domain"):
            manual_domains[entry["domain"].lower()] = (entry, expiry)
        else:
            items.append({
                "kind": "subscription", "name": entry["name"], "expires_on": expiry.isoformat(),
                "days_left": (expiry - reference_date).days, "category": entry.get("category") or "Renewal",
                "note": entry.get("note") or "", "source": "manual",
            })

    domains = target_domains(config)
    for domain in domains:
        if domain in manual_domains:
            entry, expiry = manual_domains[domain]
            items.append({
                "kind": "domain", "name": domain, "expires_on": expiry.isoformat(),
                "days_left": (expiry - reference_date).days, "source": "manual",
                "note": entry.get("note") or entry.get("name") or "",
            })
            continue
        try:
            info = lookup(domain)
        except Exception as error:  # noqa: BLE001
            info = {"expires_on": None, "source": "unavailable",
                    "note": f"lookup failed ({type(error).__name__}) — add to subscriptions.json"}
        expiry = parse_date(info.get("expires_on")) if isinstance(info, dict) else None
        if expiry:
            items.append({
                "kind": "domain", "name": domain, "expires_on": expiry.isoformat(),
                "days_left": (expiry - reference_date).days,
                "source": info.get("source", "registry"), "note": info.get("note") or "",
            })
        else:
            note = (info.get("note") if isinstance(info, dict) else None) or "not published — add to subscriptions.json"
            items.append({
                "kind": "domain", "name": domain, "expires_on": None, "days_left": None,
                "source": info.get("source", "unavailable") if isinstance(info, dict) else "unavailable",
                "note": note,
            })
    for domain, (entry, expiry) in manual_domains.items():
        if domain in domains:
            continue
        items.append({
            "kind": "domain", "name": domain, "expires_on": expiry.isoformat(),
            "days_left": (expiry - reference_date).days, "source": "manual",
            "note": entry.get("note") or entry.get("name") or "",
        })

    def renewal_order(item):
        days = item["days_left"]
        return (days is None, days if days is not None else 10 ** 9, item.get("name", ""))

    items.sort(key=renewal_order)
    return items, issues


def generate_summary(history, state, boundary, subscriptions=None, domain_lookup=None):
    config = state["_meta"]["config"]
    settings = config["settings"]
    names = [target["name"] for target in config["targets"]]
    start = previous_boundary(boundary)
    previous_start = previous_boundary(start)
    current = weekly_report._window(
        history, names, settings, start, boundary,
        minimum_days=minimum_monitored_days(start, boundary))
    previous = weekly_report._window(
        history, names, settings, previous_start, start,
        minimum_days=minimum_monitored_days(previous_start, start))
    incidents = weekly_report._incident_stats(history, names, start, boundary)
    same_measurements = all(
        current["endpoints"][name]["measurement_ids"] == previous["endpoints"][name]["measurement_ids"]
        and len(current["endpoints"][name]["measurement_ids"]) == 1 for name in names)
    comparable = (current["measurement_consistent"] and previous["measurement_consistent"]
                  and same_measurements and current["sufficient_data"] and previous["sufficient_data"]
                  and previous["latency_samples"] > 0)
    median_change = weekly_report._change(current["median_ms"], previous["median_ms"]) if comparable else None
    p95_change = weekly_report._change(current["p95_ms"], previous["p95_ms"]) if comparable else None
    if comparable and (median_change is None or p95_change is None):
        comparable = False
    comparison_note = None
    if not comparable:
        if not current["measurement_consistent"] or not previous["measurement_consistent"]:
            comparison_note = "probe definition changed"
        elif not same_measurements:
            comparison_note = "probe definitions differ between months"
        elif not previous["sufficient_data"]:
            comparison_note = f"previous month covered {previous['observed_days']}/{previous['expected_days']} days"
        elif not current["sufficient_data"]:
            comparison_note = f"current month covered {current['observed_days']}/{current['expected_days']} days"
        else:
            comparison_note = "incomparable coverage"
    for name in names:
        endpoint = current["endpoints"][name]
        prior = previous["endpoints"][name]
        endpoint["median_change_percent"] = (
            weekly_report._change(endpoint["median_ms"], prior["median_ms"]) if comparable else None)

    latest = None
    for sample in history:
        stamp = monitor.parse_timestamp(sample["ts"]).astimezone(datetime.timezone.utc)
        if stamp < boundary and not sample.get("boundary_anchor"):
            latest = sample
    freshness_seconds = (int((boundary - monitor.parse_timestamp(latest["ts"]).astimezone(datetime.timezone.utc)).total_seconds())
                         if latest else None)
    latest_results = latest["results"] if latest else {}
    stale_boundary = latest is None or freshness_seconds > settings["stale_after_seconds"]
    failed_in_window = any(value["failures"] for value in current["endpoints"].values())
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
        observations.append(
            f"Monitoring covered {current['observed_days']}/{current['expected_days']} days with "
            f"{current['observed_checks']} endpoint checks; availability is insufficient, not downtime.")
    elif current["observed_days"] < current["expected_days"]:
        observations.append(
            f"Monitoring covered {current['observed_days']}/{current['expected_days']} days; "
            f"availability reflects recorded checks only.")
    if not current["measurement_consistent"]:
        observations.append("A probe definition changed within the month; availability and comparison are withheld.")
    failing = sorted(((name, value["failures"]) for name, value in current["endpoints"].items() if value["failures"]),
                     key=lambda item: item[1], reverse=True)
    if failing:
        observations.append(f"{len(failing)} endpoints recorded failed checks; most: {failing[0][0]} ({failing[0][1]}).")
    elif current["sufficient_data"] and current["observed_checks"]:
        observations.append(f"All {current['observed_checks']} recorded endpoint checks passed; no confirmed downtime.")
    if stale_boundary:
        observations.append("No observation within the stale threshold before the boundary; verify the Actions schedule.")

    reference_date = boundary.astimezone(monitor.TEHRAN).date()
    renewals, renewal_issues = collect_renewals(state, config, subscriptions or [], reference_date, domain_lookup)
    expired_count = sum(1 for item in renewals if item["days_left"] is not None and item["days_left"] < 0)
    due_soon_count = sum(1 for item in renewals
                         if item["days_left"] is not None and 0 <= item["days_left"] <= RENEWAL_ALERT_DAYS)
    unknown_expiry_count = sum(1 for item in renewals if item["days_left"] is None)

    month_start_local = start.astimezone(monitor.TEHRAN)
    return {
        "schema_version": 1,
        "boundary_utc": boundary.isoformat(),
        "month": month_start_local.strftime("%B %Y"),
        "timezone": "Asia/Tehran (UTC+03:30)",
        "window_start_utc": start.isoformat(),
        "window_end_utc": boundary.isoformat(),
        "health": health,
        "availability_percent": current["availability_percent"],
        "coverage_percent": current["day_coverage"] * 100,
        "observed_days": current["observed_days"],
        "expected_days": current["expected_days"],
        "observed_samples": current["observed_samples"],
        "observed_checks": current["observed_checks"],
        "slot_coverage_percent": current["slot_coverage"] * 100,
        "observed_slots": current["observed_slots"],
        "expected_slots": current["expected_slots"],
        "missing_slots": current["missing_slots"],
        "confirmed_downtime_seconds": incidents["downtime_seconds"],
        "incident_count": incidents["count"],
        "longest_incident_seconds": incidents["longest_seconds"],
        "longest_incident_endpoint": incidents["longest_endpoint"],
        "median_ms": current["median_ms"],
        "p95_ms": current["p95_ms"],
        "latency_samples": current["latency_samples"],
        "median_change_percent": median_change if comparable else None,
        "p95_change_percent": p95_change if comparable else None,
        "comparison_available": comparable,
        "comparison_note": comparison_note,
        "sufficient_data": current["sufficient_data"],
        "stale": stale_boundary,
        "latest_observation_utc": current["latest_observation_utc"],
        "measurement_consistent": current["measurement_consistent"],
        "freshness_seconds": freshness_seconds,
        "endpoints": current["endpoints"],
        "observations": observations[:4],
        "renewals": renewals,
        "renewal_issues": renewal_issues,
        "expired_count": expired_count,
        "due_soon_count": due_soon_count,
        "unknown_expiry_count": unknown_expiry_count,
    }


def _renewal_line(item):
    esc = lambda value: html.escape(str(value), quote=True)
    kind = item.get("kind", "subscription")
    if kind == "tls":
        prefix = f"🔐 <b>TLS</b> · {esc(item.get('label') or _hosts_label(item.get('hosts', [])))}"
    elif kind == "domain":
        prefix = f"🌐 <b>Domain</b> · {esc(item.get('name'))}"
    else:
        prefix = f"📌 <b>{esc(item.get('name'))}</b> · {esc(item.get('category') or 'Renewal')}"
    days = item.get("days_left")
    if days is None:
        return f"{prefix} · ❔ <i>{esc(item.get('note') or 'expiry unknown')}</i>"
    expiry = item.get("expires_on")
    try:
        date_text = datetime.date.fromisoformat(expiry).strftime("%d %b %Y")
    except (TypeError, ValueError):
        date_text = expiry or "unknown"
    if days < 0:
        return f"{prefix} · 🔴 <b>expired {abs(days)}d ago</b> · {date_text}"
    icon = ("🔴" if days <= 14 else "🟠" if days <= 30
            else "🟡" if days <= 60 else "🔵" if days <= 90 else "🟢")
    return f"{prefix} · {icon} <b>{days}d</b> · {date_text}"


def format_report(summary, test=False):
    esc = lambda value: html.escape(str(value), quote=True)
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
        latency = (f"<code>{weekly_report._latency(summary['median_ms'])}</code> / "
                   f"<code>{weekly_report._latency(summary['p95_ms'])}</code> · n={summary['latency_samples']}")
    else:
        latency = "unavailable"
    incidents = summary["incident_count"]
    if incidents:
        incident_line = (f"🚨 <b>{incidents}</b> incident{'s' if incidents != 1 else ''} · "
                         f"{weekly_report._duration(summary['confirmed_downtime_seconds'])} downtime · "
                         f"max {weekly_report._duration(summary['longest_incident_seconds'])}")
    else:
        incident_line = "🛡️ <b>0</b> incidents · 0m downtime"

    renewals = summary.get("renewals", [])
    expired = summary.get("expired_count", 0)
    due_soon = summary.get("due_soon_count", 0)
    unknown = summary.get("unknown_expiry_count", 0)
    if expired or due_soon:
        due_bits = []
        if expired:
            due_bits.append(f"{expired} expired")
        if due_soon:
            due_bits.append(f"{due_soon} due ≤{RENEWAL_ALERT_DAYS}d")
        renewal_status = f"🚨 {' · '.join(due_bits)}"
    elif unknown:
        renewal_status = (f"❔ {unknown} expiry date{'s' if unknown != 1 else ''} "
                          f"need{'s' if unknown == 1 else ''} attention")
    else:
        renewal_status = f"✅ nothing due within {RENEWAL_ALERT_DAYS}d"
    renewal_lines = [f"<blockquote>🔔 <b>Renewals &amp; expiry</b> · {renewal_status}"]
    renewal_lines.extend(f"• {_renewal_line(item)}" for item in renewals[:8])
    if len(renewals) > 8:
        renewal_lines.append(f"• +{len(renewals) - 8} more")
    if not renewals:
        renewal_lines.append("• No tracked renewals configured")
    renewal_lines.append("</blockquote>")

    notable = []
    def order(item):
        change_value = item[1]["median_change_percent"]
        return item[1]["failures"], change_value if change_value is not None else float("-inf")
    for name, value in sorted(summary["endpoints"].items(), key=order, reverse=True):
        if value["failures"]:
            count = value["failures"]
            notable.append(f"• {esc(name)} · ❌ {count} failed check{'s' if count != 1 else ''}")
        elif value["median_change_percent"] is not None and value["median_change_percent"] >= 10:
            notable.append(f"• {esc(name)} · ▲ +{value['median_change_percent']:.0f}% median")
        if len(notable) == 3:
            break

    notes = []
    if summary.get("stale"):
        notes.append("⚠️ <i>Latest observation is stale at the boundary.</i>")
    if not summary.get("measurement_consistent", True):
        notes.append("⚠️ <i>Probe definition changed — availability and comparison withheld.</i>")
    if not summary.get("sufficient_data", True):
        notes.append(f"⚠️ <i>Limited coverage: {summary['observed_days']}/{summary['expected_days']} days monitored.</i>")
    for issue in summary.get("renewal_issues", [])[:2]:
        notes.append(f"⚠️ <i>{esc(issue)}</i>")

    prefix = "🧪 <b>TEST · Monthly Ops</b> · <i>Mahansco</i>" if test else "📅 <b>Monthly Ops</b> · <i>Mahansco</i>"
    lines = [
        prefix,
        f"🗓 <i>{esc(summary['month'])} · Tehran</i>", "",
        f"{icons.get(status, '⚪')} <b>{esc(status)}</b> · <b>{availability}</b>",
        f"📡 {summary['observed_days']}/{summary['expected_days']} days · "
        f"{summary['observed_samples']} runs · {summary['observed_checks']} checks",
        incident_line,
        f"⚡ median / p95: {latency}",
        f"📊 MoM: {comparison}", "",
        *renewal_lines,
    ]
    if notable:
        lines.extend(["", "<blockquote>🔥 <b>Reliability watchlist</b>", *notable, "</blockquote>"])
    if notes:
        lines.extend(["", *notes])
    lines.extend(["", f'🔗 <a href="{DASHBOARD_URL}">Open live dashboard</a>'])
    text = "\n".join(lines)
    if len(text) > 4096:
        raise ValueError("monthly report exceeds Telegram's 4096-character limit")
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
    subscriptions = load_subscriptions()
    summary = generate_summary(history, state, boundary, subscriptions)
    report = format_report(summary, test=args.test_send)
    print(report)
    if not (args.send or args.test_send):
        return 0
    tracking_path = os.path.join(os.path.dirname(monitor.STATE_PATH), "monthly_report.json")
    tracking = monitor.load_json(tracking_path, {"schema_version": 1, "last_sent_boundary_utc": None, "latest": None})
    if args.send and not args.resend and tracking.get("last_sent_boundary_utc") == boundary.isoformat():
        print("Monthly report already sent for this boundary; skipping duplicate.")
        return 0
    if not monitor.telegram(report):
        print("Monthly report delivery failed; report window was not advanced.")
        return 1
    if args.send:
        same_window = tracking.get("last_sent_boundary_utc") == boundary.isoformat()
        tracking.update({
            "schema_version": 1,
            "last_sent_boundary_utc": boundary.isoformat(),
            "last_delivery_utc": monitor.utcnow().isoformat(),
            "delivery_count": tracking.get("delivery_count", 0) + 1 if same_window else 1,
            "latest": summary,
        })
        monitor.dump_json_atomic(tracking_path, tracking)
    print("Monthly report accepted by Telegram API." if not args.test_send
          else "Monthly report TEST accepted by Telegram API.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
