import copy
import datetime as dt
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import monitor
import monthly_report


UTC = dt.timezone.utc


class MonthlyReportTests(unittest.TestCase):
    def setUp(self):
        self.boundary = dt.datetime(2027, 1, 1, 5, 30, tzinfo=UTC)
        self.start = dt.datetime(2026, 12, 1, 5, 30, tzinfo=UTC)
        self.previous_start = dt.datetime(2026, 11, 1, 5, 30, tzinfo=UTC)
        self.settings = copy.deepcopy(monitor.SETTINGS)
        self.settings.update(expected_interval_seconds=14400, minimum_coverage=.9, retention_days=70)
        self.state = {
            "_meta": {"config": {"schema_version": 2, "settings": self.settings,
                                 "targets": [{"name": "Example", "hostname": "www.example.com",
                                              "check_kind": "semantic"}]}},
            "Example": {"up": True, "fail_streak": 0, "cert_not_after": "2027-02-21",
                        "cert_issuer": "Let's Encrypt", "cert_days_left": 51,
                        "cert_failure_streak": 0},
        }

    def period_samples(self, start, end, latency=100):
        samples = []
        stamp = start + dt.timedelta(hours=23)
        while stamp < end:
            samples.append({
                "ts": stamp.isoformat(),
                "results": {"Example": {"ok": True, "confirmed_up": True, "latency_ms": latency,
                                        "status_code": 200, "detail": "OK"}},
            })
            stamp += dt.timedelta(days=1)
        return samples

    def domain_lookup(self, domain):
        return {"expires_on": "2027-06-01", "source": "rdap"}

    def test_boundary_is_first_of_month_0900_tehran(self):
        local_boundary = dt.datetime(2027, 1, 1, 9, 0, tzinfo=monitor.TEHRAN)
        self.assertEqual(monthly_report.report_boundary(local_boundary), self.boundary)
        self.assertEqual(monthly_report.report_boundary(dt.datetime(2026, 12, 26, 12, 0, tzinfo=UTC)),
                         dt.datetime(2026, 12, 1, 5, 30, tzinfo=UTC))
        self.assertEqual(monthly_report.previous_boundary(self.boundary), self.start)
        self.assertEqual(monthly_report.previous_boundary(self.start), self.previous_start)
        self.assertEqual(monthly_report.minimum_monitored_days(self.start, self.boundary), 16)

    def test_month_window_metrics_comparison_and_incident(self):
        previous = self.period_samples(self.previous_start, self.start, latency=80)
        current = self.period_samples(self.start, self.boundary, latency=100)
        current[10]["results"]["Example"].update(
            ok=False, confirmed_up=False, incident_started_utc=current[10]["ts"], detail="HTTP 503")
        current[11]["results"]["Example"].update(
            ok=False, confirmed_up=False, incident_started_utc=current[10]["ts"], detail="HTTP 503")
        summary = monthly_report.generate_summary(
            previous + current, self.state, self.boundary, domain_lookup=self.domain_lookup)
        self.assertEqual(summary["month"], "December 2026")
        self.assertEqual(summary["observed_days"], 31)
        self.assertEqual(summary["expected_days"], 31)
        self.assertEqual(summary["observed_samples"], 31)
        self.assertEqual(summary["observed_checks"], 31)
        self.assertAlmostEqual(summary["availability_percent"], 29 / 31 * 100)
        self.assertEqual(summary["incident_count"], 1)
        self.assertEqual(summary["longest_incident_seconds"], 48 * 3600)
        self.assertEqual(summary["median_ms"], 100)
        self.assertEqual(summary["p95_ms"], 100)
        self.assertTrue(summary["comparison_available"])
        self.assertEqual(summary["median_change_percent"], 25)
        self.assertEqual(summary["health"], "DEGRADED")

    def test_monthly_renewals_include_tls_domains_and_manual_items(self):
        state = copy.deepcopy(self.state)
        state["_meta"]["config"]["targets"] = [
            {"name": "A", "hostname": "www.example.com"},
            {"name": "B", "hostname": "api.example.com"},
            {"name": "C", "hostname": "example.com"},
        ]
        for name in ("A", "B", "C"):
            state[name] = {"up": True, "fail_streak": 0, "cert_not_after": "2027-02-21",
                           "cert_issuer": "Let's Encrypt", "cert_failure_streak": 0}
        history = (self.period_samples(self.previous_start, self.start)
                   + self.period_samples(self.start, self.boundary))
        state["Example"] = state.get("Example", {"up": True, "fail_streak": 0})
        subscriptions = [{"name": "Hosting plan", "expires_on": "2027-01-10", "domain": None,
                          "note": "", "category": "Hosting"}]
        lookup = lambda domain: {"expires_on": "2027-01-15", "source": "rdap"}
        summary = monthly_report.generate_summary(
            history, state, self.boundary, subscriptions=subscriptions, domain_lookup=lookup)
        self.assertEqual(summary["expired_count"], 0)
        self.assertEqual(summary["due_soon_count"], 2)
        self.assertEqual(summary["unknown_expiry_count"], 0)
        self.assertEqual([item["name"] for item in summary["renewals"]],
                         ["Hosting plan", "example.com", "TLS"])
        tls = next(item for item in summary["renewals"] if item["kind"] == "tls")
        self.assertEqual(tls["expires_on"], "2027-02-21")
        self.assertEqual(tls["days_left"], 51)
        self.assertEqual(tls["hosts"], ["api.example.com", "example.com", "www.example.com"])
        self.assertEqual(tls["label"], "example.com +2")
        text = monthly_report.format_report(summary)
        self.assertIn("🚨 2 due ≤30d", text)
        self.assertIn("Hosting plan", text)
        self.assertIn("example.com +2", text)
        self.assertIn("51d", text)
        self.assertLess(text.index("Hosting plan"), text.index("Domain"))
        self.assertLess(text.index("Domain"), text.index("TLS"))

    def test_unknown_domain_expiry_and_manual_override(self):
        history = (self.period_samples(self.previous_start, self.start)
                   + self.period_samples(self.start, self.boundary))
        unavailable = lambda domain: {"expires_on": None, "source": "whois:whois.nic.ir",
                                      "note": "not published by registry — add to subscriptions.json"}
        summary = monthly_report.generate_summary(
            history, self.state, self.boundary, domain_lookup=unavailable)
        self.assertEqual(summary["unknown_expiry_count"], 1)
        self.assertEqual(summary["due_soon_count"], 0)
        text = monthly_report.format_report(summary)
        self.assertIn("1 expiry date needs attention", text)
        self.assertIn("not published by registry", text)
        calls = []
        def must_not_query(domain):
            calls.append(domain)
            raise AssertionError("manual override should avoid lookup")
        manual = [{"name": "example.com domain", "domain": "example.com",
                   "expires_on": "2027-03-01", "note": "Registrar panel", "category": "Renewal"}]
        summary = monthly_report.generate_summary(
            history, self.state, self.boundary, subscriptions=manual, domain_lookup=must_not_query)
        self.assertEqual(calls, [])
        self.assertEqual(summary["unknown_expiry_count"], 0)
        domain_item = next(item for item in summary["renewals"] if item["kind"] == "domain")
        self.assertEqual(domain_item["source"], "manual")
        self.assertEqual(domain_item["days_left"], 59)
        self.assertIn("01 Mar 2027", monthly_report.format_report(summary))

    def test_domain_failure_becomes_visible_note(self):
        history = self.period_samples(self.start, self.boundary)
        def failing(domain):
            raise TimeoutError("slow")
        summary = monthly_report.generate_summary(
            history, self.state, self.boundary, domain_lookup=failing)
        domain_item = next(item for item in summary["renewals"] if item["kind"] == "domain")
        self.assertIsNone(domain_item["expires_on"])
        self.assertIn("lookup failed", domain_item["note"])
        self.assertIn("lookup failed", monthly_report.format_report(summary))

    def test_insufficient_month_data_is_partial_not_downtime(self):
        sample_ts = self.boundary - dt.timedelta(hours=1)
        history = [{"ts": sample_ts.isoformat(), "results": {"Example": {
            "ok": True, "confirmed_up": True, "latency_ms": 100, "status_code": 200, "detail": "OK"}}}]
        summary = monthly_report.generate_summary(
            history, self.state, self.boundary, domain_lookup=self.domain_lookup)
        self.assertEqual(summary["observed_days"], 1)
        self.assertFalse(summary["sufficient_data"])
        self.assertIsNone(summary["availability_percent"])
        self.assertEqual(summary["health"], "PARTIAL DATA")
        self.assertEqual(summary["incident_count"], 0)
        text = monthly_report.format_report(summary)
        self.assertIn("availability n/a", text)
        self.assertIn("Limited coverage: 1/31 days monitored.", text)
        self.assertIn("PARTIAL DATA", text)

    def test_domain_parsers_and_rdap_whois_lookup(self):
        self.assertEqual(monthly_report.registrable_domain("app.mahansco.ir"), "mahansco.ir")
        self.assertEqual(monthly_report.registrable_domain("www.example.co.uk"), "example.co.uk")
        self.assertEqual(monthly_report.parse_date("2027-08-13T04:00:00Z"), dt.date(2027, 8, 13))
        self.assertEqual(monthly_report.parse_date("13-Aug-2027"), dt.date(2027, 8, 13))
        self.assertEqual(monthly_report.parse_date("not a date"), None)
        with patch.object(monthly_report, "_get_json", return_value={
                "events": [{"eventAction": "registration", "eventDate": "2020-01-01T00:00:00Z"},
                           {"eventAction": "expiration", "eventDate": "2027-08-13T04:00:00Z"}]}):
            self.assertEqual(monthly_report.rdap_expiry("example.com"),
                             {"expires_on": "2027-08-13", "source": "rdap"})
        with patch.object(monthly_report, "_whois_query",
                          return_value="Registry Expiry Date: 2027-08-13T04:00:00Z\n") as query:
            self.assertEqual(monthly_report.whois_expiry("example.com"),
                             {"expires_on": "2027-08-13", "source": "whois:whois.verisign-grs.com"})
            query.assert_called_once()
        with patch.object(monthly_report, "_whois_query",
                          return_value="domain: mahansco.ir\nsource: IRNIC\n"):
            result = monthly_report.whois_expiry("mahansco.ir")
        self.assertIsNone(result["expires_on"])
        self.assertEqual(result["source"], "whois:whois.nic.ir")
        self.assertIn("not published", result["note"])
        with patch.object(monthly_report, "rdap_expiry", side_effect=ValueError("404")):
            with patch.object(monthly_report, "whois_expiry", return_value=result):
                self.assertEqual(monthly_report.domain_expiry("mahansco.ir"), result)

    def test_load_subscriptions_validation(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "subscriptions.json"
            self.assertEqual(monthly_report.load_subscriptions(str(path)), [])
            path.write_text(json.dumps({"items": [
                {"name": "Hosting plan", "expires_on": "2027-03-01", "category": "Hosting"},
                {"name": "mahansco.ir", "domain": "MAHANSCO.ir", "expires_on": "2027-05-14",
                 "note": "Registrar panel"},
            ]}))
            entries = monthly_report.load_subscriptions(str(path))
            self.assertEqual(entries[0]["category"], "Hosting")
            self.assertEqual(entries[1]["domain"], "mahansco.ir")
            bad_payloads = [
                {"items": {}, }, {"items": [{"name": "", "expires_on": "2027-01-01"}]},
                {"items": [{"name": "x", "expires_on": "01/01/2027"}]},
                {"items": [{"name": "x", "expires_on": "2027-01-01", "domain": "bad domain"}]},
                {"items": [{"name": "x", "expires_on": "2027-01-01", "unknown": 1}]},
                {"items": [{"name": "x", "expires_on": "2027-01-01", "note": 3}]},
                {"items": [], "extra": True},
            ]
            for payload in bad_payloads:
                path.write_text(json.dumps(payload))
                with self.subTest(payload=payload), self.assertRaises(ValueError):
                    monthly_report.load_subscriptions(str(path))

    def test_format_report_escapes_and_uses_telegram_html(self):
        history = (self.period_samples(self.previous_start, self.start)
                   + self.period_samples(self.start, self.boundary))
        summary = monthly_report.generate_summary(
            history, self.state, self.boundary, domain_lookup=self.domain_lookup)
        summary["comparison_available"] = False
        summary["comparison_note"] = "Unsafe <value> & evidence"
        summary["renewals"] = [{"kind": "subscription", "name": "Bad <script>",
                                "expires_on": "2027-01-05", "days_left": 4,
                                "category": "Plan", "source": "manual"}]
        summary["unknown_expiry_count"] = 0
        text = monthly_report.format_report(summary, test=True)
        self.assertIn("🧪 <b>TEST · Monthly Ops</b>", text)
        self.assertIn("Unsafe &lt;value&gt; &amp; evidence", text)
        self.assertIn("Bad &lt;script&gt;", text)
        self.assertIn("<blockquote>", text)
        self.assertIn("<code>", text)
        self.assertIn('<a href="https://m3hr4nn.github.io/mahansco-uptime/">', text)
        self.assertNotIn("Monthly operations report", text)
        self.assertLess(len(text), 1500)
        self.assertLessEqual(len(text), 4096)

    def test_delivery_failure_duplicate_prevention_and_resend(self):
        history = (self.period_samples(self.previous_start, self.start)
                   + self.period_samples(self.start, self.boundary))
        with tempfile.TemporaryDirectory() as folder:
            paths = {"STATE_PATH": str(Path(folder) / "state.json"),
                     "HISTORY_PATH": str(Path(folder) / "history.json"),
                     "ROLLUP_PATH": str(Path(folder) / "uptime_daily.json")}
            subscriptions_path = str(Path(folder) / "subscriptions.json")
            Path(subscriptions_path).write_text('{"items": []}\n')
            state = copy.deepcopy(self.state)
            state["_meta"].update(last_run_utc=history[-1]["ts"], latest_observation_utc=history[-1]["ts"])
            monitor.dump_json_atomic(paths["STATE_PATH"], state)
            monitor.dump_json_atomic(paths["HISTORY_PATH"], history)
            monitor.dump_json_atomic(paths["ROLLUP_PATH"], {})
            with patch.multiple(monitor, **paths), \
                    patch.object(monthly_report, "SUBSCRIPTIONS_PATH", subscriptions_path), \
                    patch.object(monthly_report, "domain_expiry", side_effect=self.domain_lookup), \
                    patch.object(monitor, "telegram", return_value=False) as sender, \
                    redirect_stdout(io.StringIO()):
                self.assertEqual(monthly_report.main(["--send", "--at", "2027-01-01T09:00:00+03:30"]), 1)
                self.assertFalse((Path(folder) / "monthly_report.json").exists())
                sender.return_value = True
                self.assertEqual(monthly_report.main(["--send", "--at", "2027-01-01T09:00:00+03:30"]), 0)
                self.assertEqual(monthly_report.main(["--send", "--at", "2027-01-01T09:00:00+03:30"]), 0)
                self.assertEqual(sender.call_count, 2)
                self.assertEqual(monthly_report.main(["--send", "--resend", "--at", "2027-01-01T09:00:00+03:30"]), 0)
                self.assertEqual(sender.call_count, 3)
            tracking = json.loads((Path(folder) / "monthly_report.json").read_text())
            self.assertEqual(tracking["last_sent_boundary_utc"], self.boundary.isoformat())
            self.assertEqual(tracking["delivery_count"], 2)
            self.assertEqual(tracking["latest"]["month"], "December 2026")

    def test_test_send_does_not_create_tracking(self):
        history = self.period_samples(self.start, self.boundary)
        with tempfile.TemporaryDirectory() as folder:
            paths = {"STATE_PATH": str(Path(folder) / "state.json"),
                     "HISTORY_PATH": str(Path(folder) / "history.json"),
                     "ROLLUP_PATH": str(Path(folder) / "uptime_daily.json")}
            subscriptions_path = str(Path(folder) / "subscriptions.json")
            Path(subscriptions_path).write_text('{"items": []}\n')
            state = copy.deepcopy(self.state)
            state["_meta"].update(last_run_utc=history[-1]["ts"], latest_observation_utc=history[-1]["ts"])
            monitor.dump_json_atomic(paths["STATE_PATH"], state)
            monitor.dump_json_atomic(paths["HISTORY_PATH"], history)
            monitor.dump_json_atomic(paths["ROLLUP_PATH"], {})
            with patch.multiple(monitor, **paths), \
                    patch.object(monthly_report, "SUBSCRIPTIONS_PATH", subscriptions_path), \
                    patch.object(monthly_report, "domain_expiry", side_effect=self.domain_lookup), \
                    patch.object(monitor, "telegram", return_value=True) as sender, \
                    redirect_stdout(io.StringIO()):
                self.assertEqual(monthly_report.main(["--test-send", "--at", "2027-01-01T09:00:00+03:30"]), 0)
                self.assertFalse((Path(folder) / "monthly_report.json").exists())
                self.assertEqual(sender.call_count, 1)


if __name__ == "__main__":
    unittest.main()
