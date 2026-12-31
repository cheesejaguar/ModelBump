# Evaluating a migration

Use one manifest per application, environment and incumbent/candidate pair. Run the same command with different `--suite` paths to compare more models or workloads. Only compare scores from compatible datasets.

## First run

From the project checkout, try the [synthetic suite](../examples/lifecycle/.modelbump/suite.json), [six cases](../examples/lifecycle/.modelbump/cases.json) and [recorded replies](../examples/lifecycle/.modelbump/replies.json).

```bash
out=$(mktemp -d)
uv run modelbump evaluate -C examples/lifecycle --offline \
  --today 2026-12-31 --locations --diff --cache-dir "$out/cache" \
  --history-dir "$out/history" --html "$out/index.html" --report-json "$out/run.json"
uv run modelbump evaluate -C examples/lifecycle --offline \
  --previous "$out/run.json" --cache-dir "$out/cache" --html "$out/replay.html"
```

The first invocation compares 36 responses. The second reuses the scores and shows changes since the first run. A fixture recommendation is evidence about the supplied responses only. Independently review and refresh recordings after changing prompts. Keep outputs outside the scanned directory.

Copy the example's hidden `.modelbump` directory into your application. Replace the system prompt, dataset and targets. All input paths are relative to `-C`. Keep data under `.modelbump/` so legacy scans also skip it. Commit only cases and recordings cleared for the repository's audience. The scanner honors Git ignore patterns, existing path rules and line ignores. The evaluator reads explicit files even if Git ignores them.

## Define the experiment

The manifest is strict JSON with `version` 1. Both targets declare `model`, `api`, `context`, `input_per_million` and `output_per_million` in USD. Use public identifiers for model and API labels. Set `capabilities` to the supported subset of tools, json, vision, audio, reasoning and temperature. Supply ISO calendar dates in `deprecated` or `retires` when provider notices are newer than the bundled catalog. The earliest known shutdown wins. Declare `token_parameter` as `max_tokens` (default) or `max_completion_tokens`. The chat workload uses the incumbent parameter for both sides. Mismatches need a migration and another evaluation.

Set `monthly_requests` or supply both `observed_requests` and `observed_days` for a 30-day projection. Counts come from your own traffic measurements. Select `trials` (default 3), `max_tokens` (512), `system`, `dataset` and, for offline use, `fixtures`. Mark synthetic or unreviewed lanes `provisional: true` to prevent upgrade decisions while calibrating. Use reviewed negative controls and independent cases. Repeating a single example does not expand coverage.

A dataset is an array of cases. Each requires a `prompt` and nonempty `checks`. Include optional tool declarations with a name, description and parameter schema. Mark a case `critical` to reject any failing candidate assertion on that case. A fixture maps each model ID to an array in dataset order, each entry an array of exactly `trials` replies. Every reply supplies text, latency in milliseconds and input/output token counts. Optional `calls` contain name and arguments. Optional `billed_usd` overrides list pricing.

| Check `op` | Meaning of `expected` |
|---|---|
| `equals`, `contains`, `one_of` | Exact value, substring or array of acceptable values |
| `at_least` | Numeric floor |
| `schema` | Local JSON Schema with explicit types, properties, required fields, boolean additionalProperties, items, enum, const, numeric and length limits. No references or regexes. |
| `calls` | Complete ordered list of expected tool names and argument objects. Tool calls are compared as data and never dispatched. |
| `set_f1` | Array of strings. Scores overlap of unique labels using the harmonic mean of precision and recall. |
| `concepts` | Array of synonym groups. Scores the fraction represented as whole phrases, ignoring case. |
| `cosine` | Reference text. Supply a separate `vectors` map of case-folded words to equal-length local embeddings. Pooled cosine is clipped to [0,1]. Unknown words contribute zero. |

`path` is an optional array of JSON object keys and array indexes. Schema, numeric and set checks parse JSON automatically. Malformed model JSON fails the check. Per-check `threshold` defaults to 1. A failed `required` check zeroes the case. Otherwise `scoring` defaults to a weighted mean using positive `weight` values. Alternatives are `minimum` and `product`.

For custom scoring, use a postfix `formula`. The array `["c1","0.8","*","c2","0.2","*","+"]` scores the first check at 80% and the second at 20%. Up to 64 instructions can reference one-based checks, constants in [0,1], `+`, `-`, `*`, `min` and `max`. Results are clipped to [0,1]. The interpreter cannot import modules, access files or run arbitrary code. Semantic checks measure only the supplied vocabulary. Calibrate against human decisions, especially for negations, ambiguity and high-risk cases.

## How decisions work

Every case has equal weight. Each trial runs the same messages, parameters and tool definitions on both sides, alternating order. The interval uses 1,000 paired bootstrap samples of **case means** with seed 42. Repeated trials stay together. The interval measures variability across the supplied cases. A small or homogeneous sample can produce a narrow or degenerate interval. Latency uses nearest-rank percentiles. Throughput is serial requests or output tokens per second based on response times, excluding retries and backoff. Run load tests separately for concurrency limits.

- **Reject** on quality below `min_quality` (0.9), too many regressed cases (`max_regressions` defaults to 0), a failed critical check, an upper confidence bound below negative `max_loss` (0), insufficient context (`min_context` defaults to 1 plus a separate check of peak measured token usage), a deprecated target or a breached optional `max_p95_ms`. A new failed check on any paired trial counts even when the aggregate improves.
- **Investigate** incomplete runs, provisional data, unresolved compatibility, missing billing when `require_billed` is true, fewer than `min_cases` (10), or an inconclusive lower confidence bound.
- **Defer** when monthly savings fall below `min_savings` (0) or measured gains do not justify the cost. To allow a premium for quality, set a negative savings floor and positive `dollars_per_point`. Net value is monthly savings plus quality change in percentage points times that dollar amount.
- **Upgrade** only after clearing the gates with positive net value or a quality gain at break-even. Release date never supplies the benefit.

Monthly cost equals average measured request cost times projected volume with the same case mix. Use a representative sample. The dashboard distinguishes estimated calls from provider billing. Failed attempts may also be billable, and projections exclude those unknown charges.

## Live evaluations and boundaries

Only a trusted operator can enable the built-in chat adapter with `--endpoint`. Use a reviewed HTTPS chat-completions URL and set `MODELBUMP_API_KEY` in the process environment. Redirects are disabled. Plain HTTP is restricted to numeric loopback test servers, which receive no key. Never run live on an unreviewed checkout. The prompt, tools and model IDs leave the machine in this mode. Only use a gateway whose reported `usage.cost_usd` or `usage.cost` is in USD. Otherwise omit these fields and rely on the configured token rates.

Set both `--max-usd` and `--reserve-usd` to approved limits. Both default to zero. Every attempt, including each retry, consumes a full per-call reservation before dispatch. No reservation is refunded. Configure a conservative upper bound including tools and fees and enforce a hard spending cap at the provider. Local reservations cannot stop a provider from charging more for an already dispatched request. If reported cost exceeds the reservation, evaluation stops. Limits apply per invocation. Use `--max-calls` (default 20,000) and `--retries` (0 to 5, default 0) for transient errors. Inputs are limited to 8 MB each and 10,000 case-trial combinations per side.

For other protocols implement [Adapter](../src/modelbump/lifecycle/providers.py) in a trusted host process and call [run](../src/modelbump/lifecycle/runner.py). Set a stable non-secret identity including provider revision. Return a validated `Reply` and signal retryable transport errors with `Transient`. The CLI never loads repository plugins.

The cache stores scores, failed check numbers, timing, counters and cost, without text. Each successful trial is saved atomically. Use private, operator-owned directories outside the checkout (0700 on POSIX). Cache hits consume no reservation. Use separate caches for different accounts and clear or rotate them after model alias changes. History stores reports by day and run digest. Identical runs on the same day share a file. `--previous` requires the same workload and mode. Changed fixture contents invalidate cached scores but permit historical comparison. Real providers may still vary between runs.

## Review and roll back

Use `--locations` for local paths and `--diff` for a source-bearing patch. Keep both out of public logs. Mapping keys, comparison conditions, pricing tables, ambiguous registries and inactive references require manual review. Parameter detection is heuristic and file-scoped. Review pricing, token limits, request format, authorization, retry rules and failover paths against current provider documentation. Unknown catalog targets or incompatible APIs block automated changes. The evaluator uses the bundled catalog and manifest metadata independently of live catalog credentials or custom benchmark files.

`--open-pr` requires fresh live evidence, the current date, a clean tracked checkout and a verified origin. It reuses ModelBump's Git and GitHub CLI flow for the evaluated pair. Only an upgrade with eligible edits can create a draft or refresh an existing managed PR. Review the diff and evidence, run application tests and confirm rollback capacity before merging. Revert the migration commit and restore old routing and rates if a canary regresses. If the old endpoint has retired, route to a previously tested fallback instead.

## GitHub Action and machine consumers

Pin the action to a reviewed revision containing evaluation support. This repository uses the following step after checkout.

```yaml
- uses: ./
  id: evaluation
  with:
    command: evaluate
    path: examples/lifecycle
    fail-on-regression: "true"
```

The composite Action uses offline fixtures only. Give the job read-only contents access and avoid credentials. Use the `dashboard`, `report`, `recommendation` and `updates` outputs in later steps. No report is uploaded automatically. Exit 1 indicates failure or incomplete work. With `--fail-on-regression`, exit 2 signals a rejection or regressed case. Other completed results exit 0. Check the exact decision before granting any downstream approval.

Read the [versioned JSON Schema](evaluation-v1.schema.json) or run `modelbump evaluate --schema`. Consumers such as Studio should require `version == "modelbump.evaluation.v1"`, a complete report and a known mode. Prefer structured fields to parsing Markdown. The workload ID fingerprints inputs, policy, provider identity and mode. The run ID also includes date, inventory and trial evidence. Neither digest authenticates a report. Case and trial indexes are zero-based, failed check numbers are one-based. Quality and deltas are fractions. Missing estimates are null on incomplete runs. Reports include model labels, traffic, pricing, per-case scores and operational metrics. Treat them as sensitive even though prompts, responses, credentials, raw provider errors, source lines and file paths are excluded.
