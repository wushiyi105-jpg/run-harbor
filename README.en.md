# Run Harbor

A durable-run workbench for long report batches. Each task is split into observable steps, checkpoints persist the cursor and artifact hashes, interrupted runs resume from the latest checkpoint. Local summaries and reports are explicitly marked drafts; a formal weekly report requires model generation, a model judgment bound to the same run/summary, and a user publication confirmation.

Version `0.3.1`, Python 3.10+, stdlib HTTP + SQLite, no web framework. Formal publication rechecks the task/run/artifact hashes/generation/judgment and completes the run in one transaction; a changed snapshot is rejected, an identical repeat is idempotent, and a failed write rolls back the whole bundle.

## Main flow

- Create a task, queue a run, and advance exactly one step at a time.
- Checkpoint every N steps. Each advance uses a fresh fencing token; an older generation cannot start, finish, fail, publish artifacts or overwrite a newer claim.
- A restored run replays the steps after the checkpoint while artifact registration stays idempotent.
- Cancel unfinished steps, retry failed/interrupted runs (up to 3 attempts), and keep completed steps/artifacts. Retry and resume condition on the original status, attempt and checkpoint generation inside one transaction.
- Local steps produce `weekly-data.json`, `weekly-summary.draft.md`, `weekly-report.draft.md` and `weekly-report.draft.json`; the run then stops at `awaiting_model`.
- A formal `weekly-summary.md` / `weekly-report.md` / `weekly-report.json` is published only when model generation is bound to the current task/run/data digest, model judgment is bound to the same summary/core digest with verdict `low/medium`, and the user confirms publication. The manifest contains `publication_gate`.
- Four AI capabilities: judge, explain, generate, bounded tool planning. Without a model, results are `local-draft` with `generated_by=local_rules_v1` and `formal=false`.
- External calls show destination, model, fields, key fingerprint, config generation and full messages before one-time confirmation. Changing the URL, model or key after preview invalidates the receipt; redirects are rejected. The AI run pins the active attempt, so a late response or failure from an older plan round cannot overwrite a newer round or completed result.
- The UTC daily model-attempt budget is persisted and counted in the confirmation transaction; cancelling an unsent receipt does not consume it.
- Artifacts use immutable versioned objects. Publication and cleanup share SQLite's write lock, so a cleanup snapshot cannot delete a not-yet-committed object, and a committed object cannot be removed by a concurrent sweep.
- OpenAI-compatible BYOK settings; the API key is encrypted with Fernet and only a mask is rendered.

## Run

```bash
uv sync --locked
uv run python -m app.cli --db data/app.db --data data/artifacts demo
uv run python -m app.cli --db data/app.db --data data/artifacts serve --port 8765
```

Open `http://127.0.0.1:8765/app`.

## Honest boundaries

- There is no resident scheduler. UI buttons and `python -m app.cli worker` call the same `Engine.advance()`.
- Weekly data is a sample marked `sample: true`; no real data source is connected.
- Without a model, only explicit local drafts are written; a formal report is unavailable. Real model quality, real keys, multi-user permissions, screen-reader testing and a full WCAG audit are not verified in this round.
- Local single-user data directory only; no login or tenant isolation.
- Schema version 4 keeps the legacy `records` table and tests that old rows remain readable. It adds fencing tokens, AI config generations, the active AI attempt, key fingerprints and a UTC daily attempt ledger.

## Author

shiyi · 18384198104
