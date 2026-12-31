# Lifecycle implementation checklist

The review branch `codex/modelbump-lifecycle` starts at 2ca2bbf (security PR #8), one commit above main e7a9582. Keep the separate snapshot bot branch independent. No release or deployment.

- [x] Audit branches, security changes and reference workflows. Baseline `uv run --locked pytest -q` passed 190 tests. Offline sample proposed seven edits.
- [x] Validate repository inputs, run paired workloads with budgets, scoring and replay. Five focused tests pass, including resuming 7 of 36 synthetic calls.
- [x] Compare trials, gate recommendations, classify references and prepare reviewable migrations. Eight tests cover paired intervals, all four decisions, billing policy, shutdown and registry protection.
- [x] Connect CLI, Action, versioned report contract, history and standalone dashboard. Checked CLI, Action shell, local HTTP retries and JSON Schema. Chromium at 375 and 1150 px passed case expansion and filtering.
- [x] Exercise synthetic integrations, safety boundaries, build and compatibility, review rendering. 208 tests passed locally on each of Python 3.10, 3.12 and 3.13. Wheel and offline site built, installed wheel ran both examples. Ruff core rules, ty with extras, pip-audit on locked dependencies, Bandit medium and higher on lifecycle and diff checks passed.
- [x] Open [draft PR #9](https://github.com/cheesejaguar/ModelBump/pull/9) against main and check CI. [All five jobs passed at 7b24c40](https://github.com/cheesejaguar/ModelBump/actions/runs/52965045048), including the composite Action on Ubuntu and macOS and tests on Python 3.10, 3.12 and 3.13.

## Review boundaries

The examples and integration tests use only synthetic data. No paid endpoint, production workload, or production migration was exercised. Test a reviewed workload with a capped provider account before relying on cost savings. The existing scheduled catalog workflow is independent of evaluation. Select the evaluation command explicitly for evidence-based proposals.

The [operator guide](evaluation.md) covers safety, use of the schema, policy and rollback. Follow the [PR checks](https://github.com/cheesejaguar/ModelBump/pull/9/checks) for new head revisions.

## Design evidence

[Promptfoo assertions](https://www.promptfoo.dev/docs/configuration/expected-outputs/) separate deterministic checks from model-assisted evaluation. [LangSmith](https://docs.langchain.com/langsmith/evaluate-llm-application) organizes experiments around datasets and evaluators. [OpenAI evaluation guidance](https://developers.openai.com/api/docs/guides/evaluation-best-practices) emphasizes representative examples and ongoing measurement. Keep versioned cases in the application, use the same input on both sides and give reviewers case-level changes and uncertainty alongside the mean.

[OpenRouter usage accounting](https://openrouter.ai/docs/cookbook/administration/usage-accounting) exposes token counters and cost. Distinguish measured charges from list-price estimates. [OpenAI retirement guidance](https://developers.openai.com/api/docs/deprecations) distinguishes a notice from shutdown. Use the existing catalog and explicit application constraints, without treating release order as evidence.

The integration point is an exact, evaluated source/target pair tied to the checkout. Preserve ModelBump's scanner, conservative edits, literal staging and scoped PR management. Repository data defines bounded checks, never a shell command. Operators control network access and spend. Consumers should be able to read a versioned report without a Python dependency or access to examples, model outputs or credentials.
