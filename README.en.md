# Run Harbor

A durable-run workbench for long report batches. Each task is split into observable steps, checkpoints persist the cursor and artifact hashes, interrupted runs resume from the latest checkpoint, and the generated weekly data, summary and report remain downloadable.

Version `0.2.1`, Python 3.10+, stdlib HTTP + SQLite, no web framework.

## Main flow

- Create a task, queue a run, and advance exactly one step at a time.
- Checkpoint every N steps. Each advance uses a fresh fencing token; an older generation cannot start, finish, fail, publish artifacts or overwrite a newer claim.
- A restored run replays the steps after the checkpoint while artifact registration stays idempotent.
- Cancel unfinished steps, retry failed/interrupted runs (up to 3 attempts), and keep completed steps/artifacts. Retry and resume condition on the original status, attempt and checkpoint generation inside one transaction.
- Produce `weekly-data.json`, `weekly-summary.md`, `weekly-report.md`, `weekly-report.json`, plus single-file and ZIP downloads.
- Four AI capabilities: judge, explain, generate, bounded tool planning. Without a model the app uses clearly labelled `local_rules_v1` results.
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
- Real model quality, real keys, multi-user permissions, screen-reader testing and a full WCAG audit are not verified in this round.
- Local single-user data directory only; no login or tenant isolation.
- Schema version 4 keeps the legacy `records` table and tests that old rows remain readable. It adds fencing tokens, AI config generations, the active AI attempt, key fingerprints and a UTC daily attempt ledger.

## Author

Luo Zhizhi · 15071889700
