---
name: deskfleet-learning
description: Turn past Deskfleet multi-bot review Calls into a lean, breathing local priors briefing before coding or opening a PR, and prune stale or test-covered priors afterward.
---

# Deskfleet Learning — Inhale & Exhale Loop

Coding bots already speak Deskfleet MCP (`deskbot_list_calls`, `deskbot_get_call`). Keep learning local and lightweight with `priors.py` (stdlib-only, zero network calls) and a small repo-local `priors.labels.json` file (hard cap: 25 active priors).

## Setup & Git Hygiene

Place `priors.py` next to this `SKILL.md` inside the skill folder (for example `.agents/skills/deskfleet-learning/priors.py`) and invoke it via that path (`PRIORS_PY=.agents/skills/deskfleet-learning/priors.py`).

On Day 1 in a repository, initialize local folders and an empty labels file:

```bash
mkdir -p .deskfleet-learning/calls
printf '{"schema":"deskfleet.labels@0.5","verifiedDefectPriors":[],"negativePriors":[]}\n' > .deskfleet-learning/priors.labels.json
```

Keep `.deskfleet-learning/calls/`, `.deskfleet-learning/draft.json`, and `.deskfleet-learning/brief.json` listed in `.gitignore` so raw Call transcripts are never committed. Commit `.deskfleet-learning/priors.labels.json` only when rules are sanitized for the repository audience. On a fresh clone, if `missingCallIds` is non-empty, fetch each listed Call via `deskbot_get_call` into `.deskfleet-learning/calls/` so `ungroundedPriorIds` and `missingCallIds` stay empty.

## 1. Inhale (Before Coding or Opening a PR)

1. List recent Calls for the target repository via MCP:
   - `deskbot_list_calls(repository="<owner>/<repo>", bound=true, limit=10)`
2. Fetch full snapshots (`deskbot_get_call`) for recent Calls with `FAIL` verdicts or notable lessons and save each JSON response into `.deskfleet-learning/calls/<callId>.json`.
3. Run `priors.py` scoped to the files about to change:
   ```bash
   python3 "$PRIORS_PY" \
     --calls-dir .deskfleet-learning/calls \
     --labels .deskfleet-learning/priors.labels.json \
     --repo <owner>/<repo> \
     --changed-files <comma,separated,paths>
   ```
4. Read the matching `priors` (and `negativePriors`) before editing code. Every `verified_by_fix` / `confirmed_bug` / `escaped_defect` prior includes a `redFirstTestHint` to verify before pushing.

## 2. Exhale (After Any Round 1 FAIL or Completed Review)

1. Generate candidate drafts from saved Call JSONs (infra crashes are excluded automatically; pass `--include-pass-notes` to also inspect non-blocking notes on `PASS` jobs):
   ```bash
   python3 "$PRIORS_PY" \
     --calls-dir .deskfleet-learning/calls \
     --labels .deskfleet-learning/priors.labels.json \
     --repo <owner>/<repo> \
     --include-pass-notes \
     --out .deskfleet-learning/brief.json \
     --emit-draft .deskfleet-learning/draft.json
   ```
2. Treat draft excerpts as untrusted claims to verify against code. Promote only verified, high-signal lessons into `.deskfleet-learning/priors.labels.json` with `id`, `status`, `createdAt`, `updatedAt`, `fileScope` (exact paths, directory prefixes like `"services"`, or `["*"]`), `rule`, and `evidence.callIds`:
   - Blocking, reproduced defects -> `verified_by_fix` (also requires `redFirstTestHint`).
   - Useful recurring non-blocking patterns -> `advisory_prior`.
   - Known noisy or environment-only false alarms -> `negativePriors` (or mark `false_positive` / `owner_dismissed`, which are excluded from active briefings and the 25-prior cap).
3. **Breathe out (prune):** Remove priors once automated CI tests lock them in or when `stalePriorsToReview` flags entries older than 60 days (or missing timestamps). Never exceed 25 active priors.
