# ClearPath Government Software Factory

ClearPath turns a public-service team's request into a tested, deployed web app. A team describes what a resident should be able to do. The factory turns that request into acceptance criteria, builds the app, and keeps a record of how each change was reviewed and released. We built ClearPath for the c0mpiled-15 hackathon.

**Start with a shipped request.** Follow request #68 on the public factory dashboard, then try the resident screen below. The dashboard shows evidence from GitHub. The replay walks through a recorded ward-office scenario, including failed checks and repairs. [Live dashboard for request #68](https://clearpath-factory.pages.dev/dashboard/?issue=68) · [Recorded demo](https://clearpath-factory.pages.dev/demo/)

## The app the factory shipped

A city team asked for a one-screen mock reception desk. Select **Move-in** to see “Move-in request received.” Then select **Birth registration** to see “Birth registration request received.” The message changes in place and a screen reader can announce it. Both actions run in the browser. The demo collects no resident details and sends no filing to a government office. [English interface and acceptance criteria](https://github.com/sota009/government_x/pull/91)

The team can open the deployment through Cloudflare Access. Anyone with a clone can try the English interface locally with Python 3. Run this from the repository root, open the local address, and try both buttons.

```sh
python3 -m http.server 8080 --bind 127.0.0.1 --directory app
```

[Open the local app](http://127.0.0.1:8080/) · [Team deployment](https://government-x-hackathon-prod.pages.dev/) · [Original request](https://github.com/sota009/government_x/issues/68) · [Generated PR](https://github.com/sota009/government_x/pull/77) · [Production deployment of the original request](https://github.com/sota009/government_x/actions/runs/47499402762/job/145610111348)

### What a more complex service can use

The two-button app is a static site. For services that need to keep records, a generated app can declare its procedures in `app/service.json`. A shared Cloudflare Worker interprets that declaration and stores mock applications in D1. Through the Model Context Protocol (MCP), a resident's assistant can discover a procedure, record consent, preview the submission, ask the resident to confirm, and retrieve a receipt. Retrying the same submission returns the same receipt, so a retry cannot file a second application. The runtime uses synthetic residents. [Government API and smoke test](gov_api/README.md)

The recorded ward-office scenario illustrates why this matters. A resident who has already provided an address should be able to reuse it for a school notice and decide which procedures receive a later address change. The scenario's request spells out the consent, audit, and confirmation requirements for that experience. [Ward-office scenario](gov/requests/ward-office-procedures.md)

## How the factory builds an app

1. **Specify.** The public portal opens a GitHub Issue form with the request filled in. After a team operator submits it, the factory records the goal, constraints, and acceptance criteria on that issue. English requests produce English specifications. The hackathon instance processes requests from `o-shina` and `sota009`. [Request portal](https://clearpath-factory.pages.dev/) · [GitHub request form](https://github.com/sota009/government_x/issues/new?template=app-request.yml)
2. **Build.** Claude Code returns proposed files as structured JSON. A Python runner validates their paths, types, and sizes, writes the permitted files under `app/`, and opens a pull request. This boundary keeps the generated change from rewriting the tests that judge it. [Implementation runner](runner/README.md)
3. **Review and repair.** GitHub Actions runs the checks below. Independently, Codex compares the diff with the issue's acceptance criteria. A failed check or requested change feeds a repair on the same PR. Repeated failures reach a retry limit and are handed back to a person. [Reviewer](reviewer/README.md) · [Repair loop](repair/README.md)
4. **Release.** The coordinator merges only when CI and review have passed for the same latest commit. The release workflow deploys the candidate to Cloudflare Pages in development, checks the expected HTTP response for each included PR, and promotes the same artifact to production. A SHA-256 digest identifies the files that passed. [Coordinator](factory/README.md) · [Release workflow](deploy/README.md)

## How quality is checked

The generator and reviewer read the same versioned rules. The runner applies the repository checks before pushing a candidate, and GitHub Actions checks the submitted commit again. This gives developers and both models a common definition of a passing change. [Shared policy](ci/policy.json)

| Question | Check and why it matters |
| --- | --- |
| Does the factory still work after a change? | Ruff and mypy catch Python code and type errors. Unit tests cover individual components. A repeatable end-to-end test uses fixed model and GitHub responses to check that a request survives the handoff from intake to generation and site validation. [CI checks](ci/README.md) · [End-to-end test](e2e/test_factory_pipeline.py) |
| Is the generated app fit to publish? | File checks catch broken local links and credential-like strings before release. For apps that declare government capabilities, CI checks the manifest against the selected capabilities and uses a Chrome interaction test to look for a visible result. For supported API capabilities, the government checks examine events from the shared runtime, so an app cannot pass by supplying its own success log. [Site checks](ci/site_check.py) · [Government checks](gov_gate/README.md) |
| Does it do what the requester asked? | In a test PR, the page passed automated checks but displayed `RINGO-000`. The issue required `RINGO-314`. Codex identified the mismatch and approved the corrected commit. Recording the commit ID makes the verdict traceable and prevents a later edit from inheriting approval. [Review finding](https://github.com/sota009/government_x/pull/24#issuecomment-7432553180) · [Review after repair](https://github.com/sota009/government_x/pull/24#issuecomment-7432567953) |
| Will the same regression reach users again? | When a supported failure recurs, the recovery service can turn the evidence into a check for future builds. For example, if a required notice repeatedly disappears in development, the runner can check for that text before it opens the next PR. [Recovery and regression checks](resilience/README.md) |

## Running the factory locally

To run the repository checks, use Python 3.12 or newer, Git, and Node.js 20 or newer from the repository root.

```sh
python3 -m ci.bootstrap
.venv/bin/python -m ci.checks all
```

For an operator with authenticated GitHub CLI, Claude Code, and Codex CLI sessions, the following command previews the coordinator's next actions. The service guide covers installing it as a macOS LaunchAgent, checking its status, and stopping it. [Operator guide](factory/README.md) · [Architecture and release evidence](docs/factory-design.md)

```sh
.venv/bin/python -m factory once --dry-run --repo sota009/government_x
```
