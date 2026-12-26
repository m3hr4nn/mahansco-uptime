# Monthly report development

Date: 2026-12-26 (Asia/Tehran)

## Scope

Add a calendar-month report that combines reliability metrics with a renewal watchlist
for SSL certificates, registration domains and manual subscriptions. The first
scheduled delivery is 2027-01-01 09:00 Asia/Tehran, covering December 2026.

## Implementation

### Report engine (`monthly_report.py`)

- Boundary: latest 1st-of-month 09:00 Asia/Tehran time; report window is the complete
  preceding calendar month, with the month before as comparison when both windows have
  sufficient monitored days and matching probe definitions.
- Reuses the honest observed-availability, incident and latency calculations from
  `weekly_report.py`. Monthly day coverage requires at least half the month's 24-hour
  periods; missing checks remain gaps, never downtime.
- Telegram message uses compact emoji-led HTML sections: monthly operations status,
  coverage/checks, incidents, latency and month-over-month comparison, a blockquote
  renewal/expiry list with urgency colors, optional reliability watchlist, warnings and
  dashboard link. Test mode uses the `🧪 TEST · Monthly Ops` prefix.
- Tracking is stored in `docs/monthly_report.json`; duplicate sends per boundary are
  prevented, failed Telegram delivery does not advance tracking, `test` does not advance
  it and `resend` is a controlled override.
- CLI supports preview, `--send`, `--test-send`, `--resend`, and deterministic `--at`.

### Renewal data sources

- **TLS certificates:** read from target state metadata (`cert_not_after`,
  `cert_issuer`, `cert_failure_streak`) already collected every four hours; services
  sharing the same expiry and issuer are grouped into one entry.
- **Registration domains:** derived from configured target hostnames (registrable
  domain, including common second-level suffixes). Lookup tries public RDAP
  (`https://rdap.org/domain/<domain>`) first, then WHOIS port 43 (IANA referral or known
  registry server), and parses standard expiry fields/dates.
- **Registries hiding expiry:** IRNIC does not publish `.ir` registration/expiry dates
  in WHOIS or RDAP. The report reports these as `❔ expiry unknown` with a reminder
  instead of fabricating a date.
- **Manual overrides/additions:** `subscriptions.json` (`{"items": [...]}`) accepts
  `name`, `expires_on` (YYYY-MM-DD), optional `domain` (overrides auto lookup for that
  domain), `category` and `note`. See `examples/subscriptions.example.json`.
- Urgency ordering: expired/≤14 days red, ≤30 days orange, ≤60 days yellow, ≤90 days
  blue, otherwise green. Due-within-30-days items are highlighted at the top of the
  renewal block, and TLS inspection failures appear as notes.

### Workflow, persistence and dashboard

- `.github/workflows/monitor.yml` adds the first-of-month cron `30 5 1 * *` and a
  `workflow_dispatch` `monthly_report` choice (`none`/`preview`/`test`/`send`/`resend`).
- Scheduled and dispatched report actions skip the normal monitor job; the monthly job
  validates config, runs monthly tests, previews, delivers when requested, persists
  `docs/monthly_report.json`, and uploads a recovery artifact on failure.
- `scripts/persist-state.sh` includes `docs/monthly_report.json` when present.
- Retention increased from 35 to 70 days (`targets.json`) so current and previous
  calendar-month windows remain available for comparison.
- Dashboard gains a “Latest monthly report” card that reads `docs/monthly_report.json`
  and shows observed availability, HTTP latency, incidents, renewal due count, tracked
  renewal items with urgency icons and notes. It remains “pending” until the first real
  monthly report is delivered.

## Verification

- `test_monthly_report.py`: boundary/month arithmetic, monthly metrics/incidents,
  month-over-month comparison, TLS grouping, domain + manual renewal ordering and
  urgency, unavailable/disabled domain expiry, manual override, domain lookup parsers
  (RDAP/WHOIS), subscription validation, Telegram HTML escaping/format, delivery
  failure/duplicate/resend/test tracking, insufficient coverage handling.
- All Python tests (58+) and browser-logic tests (15) pass; config validation and
  byte-compilation pass.
- Live preview against production data (with `--at 2027-01-01T09:00:00+03:30`) renders
  the compact monthly card and reports `.ir` expiry as unknown without failing.

## Rollback

- Pre-change checkpoint tag: `checkpoint-20261226-pre-monthly-report`.
- Revert the monthly report commits or restore files from that tag; no generated probe
  observations were changed by development tests. `docs/monthly_report.json` can remain
  harmlessly present if only the schedule/report job is disabled.
