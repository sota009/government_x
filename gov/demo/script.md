# Gov pack demo script (~2 min)

Spoken word count target: under 250. Brackets are placeholders, not claims.

## Spoken

Agencies do not want another one-off app repo. They want a factory that can ship many services and still pass the same compliance bar.

We built a government pack, not a product. You give the generic factory a public-sector app request. The pack injects baseline requirements from `gov/profile/gov_baseline.yaml`, forces every generated app to ship `gov-manifest.json`, and runs gates G1 through G8 on the build output.

Example request: a once-only benefits flow where data verified in one procedure is reused in another office, with provenance and consent, and citizens can file through their own agent on an MCP interface the app exposes. The pack makes the factory require that interface; gate G8 checks it.

Watch run one on the monitor. Workers build slices of the generated app. Seeded failures F1 through F5 trip G1, G2, G6, G7, and G8. The factory repairs each one. All gates green. Deploy.

Then swap the request to a certificate-request app. Run two. Same pack, no factory core change. Gates pass on the first attempt.

The generated apps are demos. The sell is the tuned factory plus gates plus domain packs for SNAP rules, fixtures, and permits later.

Metrics after the live run: [METRIC: gate_pass_rate], [UNVERIFIED: state eligibility vendors buying factory licenses].

## Shot list

1. Title: Government pack · factory monitor
2. Request card: once-only benefits + citizen MCP (synthetic)
3. Monitor: G1–G8 scoreboard, F1→F5 repair feed
4. Command palette or sidebar: switch to certificate-request run
5. Close: `gov/gates/run_all.py` + demo URL