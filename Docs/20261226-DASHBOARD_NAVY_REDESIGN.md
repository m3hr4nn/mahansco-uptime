# Dashboard navy redesign

Date: 2026-12-26 (Asia/Tehran)

## Design

The dashboard was restyled to follow the clean status-page visual language of the
UptimeRobot "Is it down?" page while using Mahansco's navy-blue palette. No external
assets, fonts, branding or prose were copied. The implementation keeps the repository's
existing static, dependency-free HTML/CSS/JS structure.

- Navy canvas (`#071426`) with flat navy cards (`#0d1d35` / `#102442`), thin blue-gray
  borders and restrained shadows instead of heavy glass blur.
- Status hero with a circular status icon, live headline and freshness pill, matching
  the reference page's top-of-page status hierarchy.
- Individual overview metric tiles, active warnings card, weekly analysis card, service
  cards, monitoring history chart/timeline, incident history and "How monitoring works"
  cards.
- Green/red/amber status accents paired with text labels; AA contrast checked for text,
  muted copy, links and active controls on navy surfaces.
- Responsive two-column desktop layout collapsing cleanly to a single column at tablet
  and a touch-friendly 390 px mobile layout. Reduced-motion preferences are respected.

## Availability presentation alignment

The dashboard service cards previously still used the 90% four-hour-slot gate and
therefore displayed `Insufficient data` even when all observations succeeded. They now
show the observed availability percentage explicitly labelled `observed`, alongside
monitored days (`observedDays/expectedDays`) and slot coverage in details. Missing
schedules remain visible as reduced coverage and are never treated as downtime or
successful uptime.

The latest delivered weekly report snapshot in `docs/weekly_report.json` was recomputed
for its existing `2026-12-23T05:30:00+00:00` boundary using the corrected weekly logic,
without sending a Telegram message or advancing report tracking. It now shows
`HEALTHY`, `100.00% observed`, `7/7 days monitored`, `22 samples · 132 endpoint checks`
and the comparable week-over-week latency analysis.

## Files changed

- `docs/index.html` — semantic status-page structure and new supporting sections.
- `docs/status.css` — navy flat-card design system and responsive layout.
- `docs/status.js` — status hero SVG icons, observed availability/monitored-day display.
- `docs/weekly_report.json` — normalized snapshot for the already-delivered weekly window.
- `tests/status.test.js` — updated availability coverage/observed behavior assertions.
- `README.md` — dashboard and availability documentation updated.

## Verification

- 47 Python tests pass.
- 14 browser-logic tests pass.
- `python3 monitor.py --validate` and Python byte-compilation pass.
- Headless Chrome renders verified at 1440 px desktop and 390 px mobile widths.
- No Telegram message was sent; generated probe observations were not altered.

## Rollback

- Pre-implementation checkpoint tags remain `checkpoint-20261226-pre-weekly-fix` and
  `checkpoint-20261226-main`.
- Revert the UI commit or restore the previous `docs/status.*`, `docs/index.html` and
  README versions from Git history; generated probe history is independent.
