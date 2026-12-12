# On-Call Triage Agent

AI agent that sits between monitoring tools and the on-call engineer: filters noise, runs RCA, proposes a fix the on-call approves in one click, and documents every incident. Student project (HIT entrepreneurship program) with Vicarius's CTO as mentor. Team of 4, not split into pairs and with no fixed roles (decided 2026-12-12). Demo in about two months from 2026-11-14.

## Read these first
- `docs/plan/user-flow-plan.md` — the plan and source of truth: decisions, flow, scenarios, build order. Read it before proposing or changing anything.
- `docs/contract/contract.md` — the shared contract between agent and dashboard (entities, states, action catalog, report). Draft, not yet approved by the team.
- `docs/contract/examples/` — example JSON files the dashboard is built against.
- `docs/intent/on-call-agent.md` — the original intent statement, updated to match the plan.
- `docs/team/simulation-guide.md` — what the simulation is and a hands-on walkthrough, for someone new.
- `mock-data/scenarios/README.md` and `simulator/README.md` — the unified scenario set, and the simulator and scorer that run on it.

If the plan and another document disagree, the plan wins and the other document gets fixed.

## Current status
- Built: 24 unified scenarios (`mock-data/scenarios/`), the simulator and the scorer (`simulator/`, Python standard library only).
- Not built: the agent, the runner that drives it against the simulator, and the dashboard. No tech stack chosen for them yet.
- Waiting for the team: review of the contract (chapter 7, the agent's tools, included), approval of the three draft scenarios, and the confidence table proposal in `docs/team/2026-12-08-classification-confidence.md`.
- Known bug: `get_traces` ignores the session clock and returns all traces from the start (6 otel cases, all in the test set).

## Commands (from the repo root)
- `python simulator/server.py` — start the simulator on port 8700.
- `python mock-data/scenarios/build.py`, then `python mock-data/scenarios/validate.py` — rebuild and check the scenarios.
- `python simulator/evaluate.py --oracle` — check the scorer; must be 100% with 0 safety failures.
- `python -m unittest discover -s simulator` — tests of the scorer and the simulator.

## Rules that must not be broken
- Never auto-close a real incident as noise. Waking the on-call for nothing is always preferable.
- The agent never executes an action without the on-call's approval.
- Only P1 and P2 wake the on-call, and they always do, even when the agent suspects noise.
- RCA comes before the Hotfix proposal. The minimal fix (Hotfix) is proposed before a full Remediation.
- A proposal below HIGH confidence is always shown with the red flag.
- Proposed actions come only from the action catalog. Code fixes are out of scope.
- There is no access to Vicarius systems. Alerts, logs and runbooks are either written by the team, or recorded from the OpenTelemetry Demo with real injected faults (`mock-data/sources/otel/`, see `docs/research/otel-vicarius-scenarios.md`). Never hand-edit recorded log lines; only `expected.json` is written by hand.

## Working conventions
- Documents are written in Hebrew. Field names, enum values and code are in English.
- In Hebrew text, start every line with Hebrew so it renders right-to-left; keep English terms mid-sentence.
- Do not route open questions to the mentor (Yossi). The team decides, with a recommended default.
- Change a scenario only in its source folder under `mock-data/sources/` (`db`, `latency`, `deployment`, `api`, `otel`, `secops-extra`), then rebuild. `mock-data/scenarios/cases/` and `knowledge/` are generated, and manual edits there are lost.
- Tune the agent only on `dev` cases. Do not use `test` cases in prompts or examples.
- When a decision changes, update the plan first, then the contract and examples that depend on it.
