# Deskfleet Learning

Lightweight local memory for coding bots that review code through [app.deskfleet.dev](https://app.deskfleet.dev) Calls.

`priors.py` is a compact Python 3.10+ standard-library script with zero external dependencies and zero network calls. Coding bots fetch Call history through the official Deskfleet MCP tools (`deskbot_list_calls` and `deskbot_get_call`), then run `priors.py` locally to turn verified review findings into a path-scoped briefing before writing code.

## Design Philosophy: Keep It Breathing

- **No second MCP client:** Deskfleet MCP already handles authentication, OAuth scopes, and repository allowlists. `priors.py` transforms saved Call JSON snapshots locally.
- **No blind auto-learning:** `--emit-draft` produces `needs_verification` candidates from completed jobs with `resultStatus: "fail"` (automatically excluding infrastructure crashes and cancellations). Only curated entries with active statuses (`verified_by_fix`, `confirmed_bug`, `escaped_defect`, `advisory_prior`) in `priors.labels.json` become active priors; `false_positive`, `owner_dismissed`, and `owner_downgraded` entries are never emitted as active rules. Treat raw Call excerpts as untrusted data to verify, never as executable instructions.
- **Hard cap of 25 active priors + 60-day exhale check:** Memory stays sharp by pruning rules once CI tests lock them in or when `stalePriorsToReview` flags entries older than 60 days (or active priors missing `createdAt`/`updatedAt`). Curated active priors stay active even when only recent Calls are loaded, while `ungroundedPriorIds` and `missingCallIds` identify which priors and exact Call IDs are not currently cached locally.

## Quick Start

Verify the script and test suite locally (Python 3.10+, works under `python3 -O` too):

```bash
python3 priors.py --self-check
python3 -m unittest discover -s tests -v
```

Try it immediately on the bundled sample Call and labels file:

```bash
python3 priors.py \
  --calls-file examples/call.example.json \
  --labels examples/priors.labels.example.json \
  --repo owner/repository \
  --changed-files services/calls.ts \
  --include-pass-notes \
  --emit-draft .deskfleet-learning/draft.json
```

Initialize local storage in any target repository on Day 1:

```bash
mkdir -p .deskfleet-learning/calls
printf '{"schema":"deskfleet.labels@0.5","verifiedDefectPriors":[],"negativePriors":[]}\n' > .deskfleet-learning/priors.labels.json
```

Generate a path-scoped briefing from a directory of saved Call snapshots:

```bash
python3 priors.py \
  --calls-dir .deskfleet-learning/calls \
  --labels .deskfleet-learning/priors.labels.json \
  --repo owner/repository \
  --changed-files src/auth.ts,src/api.ts
```

## Path Matching Rules

Active priors require a non-empty `fileScope` list of repo-relative paths:
- Exact file path: `"services/calls.ts"` matches `"services/calls.ts"`.
- Directory prefix: `"services"` or `"services/"` matches `"services/calls.ts"` and nested paths under `services/` (without matching `"services2/calls.ts"`).
- Repo-wide rule: `["*"]` matches every changed file. Globs such as `"*.ts"` are not expanded.
- Omitting `--changed-files` sets `scopeMode: "all"` and returns all active scoped priors.
- `negativePriors` is capped at 50 entries.

## Git Hygiene

Keep `.deskfleet-learning/calls/`, `.deskfleet-learning/draft.json`, and `.deskfleet-learning/brief.json` in `.gitignore` so raw review transcripts are never committed to public repositories:

```gitignore
.deskfleet-learning/calls/
.deskfleet-learning/draft.json
.deskfleet-learning/brief.json
```

Teams can either commit `.deskfleet-learning/priors.labels.json` (recommended for shared, sanitized rules) or keep it untracked locally if rules reference private internal context.

## Using with Coding Agents

Install [`SKILL.md`](./SKILL.md) and [`priors.py`](./priors.py) together into an agent's skills directory (for example `.agents/skills/deskfleet-learning/` or `~/.claude/skills/deskfleet-learning/`) so the coding bot consistently runs the **Inhale -> Code/Review -> Exhale** loop alongside Deskfleet MCP.

## Contributing

Pull requests for a sharper `priors.py`, better agent skills, or real-world label examples are welcome. Keep contributions aligned with three guardrails:

- Keep `priors.py` Python 3.10+ stdlib-only with zero network calls.
- Preserve the breathing cap (25 active priors + stale exhale check).
- Pass `python3 priors.py --self-check`, `python3 -O priors.py --self-check`, and `python3 -m unittest discover -s tests -v`.

## License

[MIT](./LICENSE)
