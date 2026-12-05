# Gov pack demo script (~2 min)

Spoken word count target: under 250. Brackets are placeholders, not claims.

## Spoken

State agencies do not need another single-purpose app repo. They need a factory that ships many services and still clears the same compliance bar.

We added a government pack, not a product. You hand the factory a public-sector app request. The pack loads `gov/profile/gov_baseline.yaml`, requires every app to ship `gov-manifest.json`, and runs gates G1 through G9 on the build output.

Example request: a once-only benefits flow where data verified in one office can be reused in another, with consent and provenance, and citizens can file through an MCP interface the app exposes. Gate G8 checks that interface.

Run one on the monitor. Workers build slices of the generated app. Seeded failures F1 through F5 trip G1, G2, G6, G7, and G8. The factory repairs each one. All gates pass. Deploy.

When something breaks, you do not hunt a separate incidents tab. Click **Explain** on the failed gate, log line, or compliance row. The drawer shows what happened, who acted, and the fix. Vendor, agency, and public views share one record with masking. F6 covers a synthetic FY2027 SNAP limit change. F7 shows a public export blocked until G9 passes.

Swap the request to a certificate app for run two. Same pack, no factory core change. Gates pass on the first attempt.

The generated apps are demos. The sell is the tuned factory, gates, and domain packs for SNAP rules, fixtures, and permits later.

Metrics after the live run: [METRIC: gate_pass_rate], [UNVERIFIED: state eligibility vendors buying factory licenses].

## Shot list

1. Title: Government pack, factory monitor
2. Overview with Explain on a failed gate
3. Explain drawer, audience switch (vendor, agency, public)
4. Command palette: “FY2027 limits”
5. Close: `gov/gates/run_all.py` plus demo URL