# ClearPath demo script (~2 min)

Spoken word count target: under 250. Placeholders in brackets are not claims.

## Spoken

SNAP caseworkers still verify income by chasing paystubs and phone calls. That takes days. Applicants drop off. Errors hit payment accuracy.

ClearPath is consent-first income verification for SNAP. Think Plaid for government. The caseworker opens a case. The applicant sees exactly which fields we ask for, employer, pay frequency, monthly gross income, and approves or declines. We fetch only consented fields from a mock payroll connector. We run the gross income test against household size. The applicant gets a plain-language notice, with appeal info if denied. Every access writes an audit event.

We do not hand-write that path once. We run a factory. Spec in. Workers build. Government gates check PII leaks, eligibility oracles, consent scope, and audit completeness. Pass, then deploy. Monitor stays on.

Watch the self-repair moment. F1 adds naive debug logging and leaks synthetic income into the log. Gate G1 goes red. The factory masks it. Green. F2 simplifies eligibility and ignores household size. Hidden fixtures fail G2. The factory restores the rule file lookup. Green again.

Same pipeline, new program pack later. Swap `rules/` and fixtures for Medicaid or a Japanese income cap. No factory code change.

Metrics we will fill after the live run: [METRIC: verification_time_minutes], [METRIC: gate_pass_rate], [UNVERIFIED: state cost-share tied to SNAP error rates].

## Shot list

1. Title card: ClearPath, consent-first SNAP income verification
2. Problem B-roll: stacked paystubs / phone tag (synthetic props only)
3. Product walk: create case → consent scopes → fetch → eligible / ineligible notice
4. Factory monitor: scoreboard G1–G4, timeline scrolling
5. F1 red→green: G1 fail chip, repair actor, G1 pass
6. F2 red→green: G2 fail, restore_rule, G2 pass + deploy
7. Repro slide: `rules/snap_fy2026.yaml` beside a Medicaid / 児童手当 pack folder
8. Close: demo URL + [METRIC] placeholders on screen
