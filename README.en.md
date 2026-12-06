# Run Harbor

A durable-run workbench for long report batches. Each task is split into observable steps, checkpoints persist the cursor and artifact hashes, interrupted runs resume from the latest checkpoint, and the generated weekly data, summary and report remain downloadable.

Version `0.2.0`, Python 3.10+, stdlib HTTP + SQLite, no web framework.

## Main flow

- Create a task, queue a run, and advance exactly one step at a time.
- Checkpoint every N steps; a restored run replays the steps after the checkpoint while artifact registration stays idempotent.
- Cancel unfinished steps, retry failed/interrupted runs (up to 3 attempts), and keep completed steps/artifacts.
- Produce `weekly-data.json`, `weekly-summary.md`, `weekly-report.md`, `weekly-report.json`, plus single-file and ZIP downloads.
- Four AI capabilities: judge, explain, generate, bounded tool planning. Without a model the app uses clearly labelled `local_rules_v1` results.
- External calls show destination, model, fields and full messages before one-time confirmation. Planning asks for a fresh confirmation after each new tool observation (max 3 rounds).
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
- Schema version 2 keeps the legacy `records` table and tests that old rows remain readable.

## Author

Luo Zhizhi · 15071889700
