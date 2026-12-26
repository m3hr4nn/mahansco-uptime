# Weekly report coverage fix

Date: 2026-12-26 (Asia/Tehran)

## Checkpoints

- Local annotated tag `checkpoint-20261226-pre-weekly-fix` points to the pre-change
  working branch HEAD (`15dcaa98bd1ee8c288316eb0d699389253feec29`).
- Local annotated tag `checkpoint-20261226-main` points to the pre-change live
  `origin/main` revision (`fe7cb853d16bdbcff59bda4a678b7f3bf6d8da16`).
- Implementation branch: `fix/weekly-report-collected-data`, created from
  `origin/main`. No generated monitor data was edited and no remote branch was pushed.

## Root cause

The scheduled workflow requests a probe every four hours, but GitHub Actions schedules
are best effort. In the checked production history, recent weeks delivered only 10-22
probe samples across all seven days (about 1-4 per day) instead of the theoretical 42
four-hour slots. The weekly report required 90% of those theoretical slots, so slot
coverage was always 24-54%. Availability, WoW comparison and overall health were all
withheld as `PARTIAL DATA` every week, even when observations covered every day.

The report also treated `app.mahansco.ir`-style boundary gaps against the five-hour
delayed threshold as a scheduling warning. Because the report boundary is fixed at
Wednesday 09:00 Tehran while GitHub may drop or delay the nearby run, that warning
fired even when the full week had observations on all seven days.

## New decision logic

- Coverage is measured in seven 24-hour monitoring periods from the weekly boundary.
  At least four periods with observations (`MINIMUM_MONITORED_DAYS = 4`) are required
  to trust weekly availability or comparison.
- The report still records theoretical four-hour slot coverage
  (`slot_coverage_percent`) and observed/expected slots for diagnostics, but they no
  longer suppress all conclusions.
- The Telegram message and dashboard show observed days, sample runs and endpoint
  checks (for example, `7/7 days monitored · 22 samples · 132 endpoint checks`).
- Availability is successful observed endpoint-slots divided by observed endpoint-slots
  when day coverage is sufficient and probe definitions are consistent. Missing
  checks remain gaps, never downtime.
- Comparison with the preceding week requires sufficient day coverage in both windows
  and matching probe-definition fingerprints. Otherwise the report says why it is
  unavailable.
- Overall health is `UNKNOWN` when stale/missing, `OUTAGE` on latest confirmed down,
  `DEGRADED` when any check failed or a confirmed incident occurred in the window,
  `PARTIAL DATA` only when fewer than four days were monitored or definitions changed,
  and `HEALTHY` otherwise.
- Freshness warnings use the eight-hour stale threshold, not the five-hour delayed
  threshold. Weekly boundary gaps within the stale window no longer trigger a false
  scheduling alarm.
- "Most affected" only lists failed checks or median slowdowns of at least 10%;
  latency improvements are no longer listed as affected endpoints. When there are no
  failures or slowdowns, it reports the slowest endpoint median from actual data.

## Validation

- Production preview at the 2026-12-23 09:00 Asia/Tehran boundary now reports:
  `HEALTHY`, `100.00% observed`, `7/7 days monitored`, `22 samples`, `132 endpoint
  checks`, `Comparison: median +5% · p95 -2% WoW`, and identifies the three comparable
  median slowdowns instead of `PARTIAL DATA`.
- Python test suite: 47 tests pass (`python3 -m unittest discover -s tests`).
- Browser-logic tests: 14 tests pass (`node --test tests/status.test.js`).
- Configuration validation and byte-compilation pass.
- No Telegram messages were sent and no production monitor data files were modified.

## Rollback

1. Before merge, return to the original branch or reset the implementation branch to
   either checkpoint tag above.
2. Production data was not changed; if any later workflow run modifies `docs/`, restore
   it from the same valid Git commit rather than editing JSON manually.
3. Revert the release commit through normal review if already merged; do not
   force-push `main`.
