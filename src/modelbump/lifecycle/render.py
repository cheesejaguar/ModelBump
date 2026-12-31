"""Standalone reports. No scripts, third party assets or response text."""

from __future__ import annotations

from html import escape
from importlib.resources import files

from .decision import Result


def rows(r: Result):
    if not r.metrics:
        return
    a, b = r.metrics["incumbent"], r.metrics["candidate"]
    yield "Quality", a.quality, b.quality, ".1%"
    for p in (50, 95, 99):
        yield f"p{p} · ms", getattr(a, f"p{p}_ms"), getattr(b, f"p{p}_ms"), ",.1f"
    yield "Requests / s", a.requests_per_second, b.requests_per_second, ".2f"
    yield (
        "Output tokens / s",
        a.output_tokens_per_second,
        b.output_tokens_per_second,
        ",.1f",
    )
    yield "Input tokens", a.input_tokens, b.input_tokens, ","
    yield "Output tokens", a.output_tokens, b.output_tokens, ","
    yield "Context", r.incumbent.context, r.candidate.context, ","
    yield "Run cost · USD", a.cost_usd, b.cost_usd, ".6f"
    yield "Estimated calls", a.estimated_calls, b.estimated_calls, ","
    yield "Monthly · USD", a.monthly_usd, b.monthly_usd, ",.2f"


def notes(r: Result):
    yield from r.reasons
    if r.error:
        yield r.error.replace("_", " ").capitalize()
    if r.ci95:
        low, high = r.ci95
        yield f"Paired 95% quality interval {100 * low:+.2f} to {100 * high:+.2f} percentage points."
    for target, life in [
        (r.incumbent, r.inventory.incumbent),
        (r.candidate, r.inventory.candidate),
    ]:
        yield (
            f"{target.model} · {life.status}"
            + (f" · deprecated {life.deprecated}" if life.deprecated else "")
            + (f" · shutdown {life.retires}" if life.retires else "")
        )
    yield from r.inventory.requirements
    yield from [x for x in r.inventory.blockers if x not in r.reasons]


def markdown(r: Result) -> str:
    p = r.policy
    lines = [
        f"## ModelBump · {r.recommendation.upper()}",
        f"\n`{r.incumbent.model}` → `{r.candidate.model}` · **{r.mode}** · {r.cases} cases × {r.trials} trials · {r.date}",
        f"\nRun `{r.run_id}` · {r.cache_hits} cached responses",
        f"\nMinimum quality {p.min_quality:.1%}, allowed loss {p.max_loss:.1%}, regression limit {p.max_regressions}, minimum monthly savings USD {p.min_savings:,.2f}.",
    ]
    if r.metrics:
        lines.extend(["\n| Measure | Incumbent | Candidate |", "|---|---:|---:|"])
        lines.extend(
            f"| {label} | {a:{fmt}} | {b:{fmt}} |" for label, a, b, fmt in rows(r)
        )
        lines.append(
            f"\nProjected savings **USD {r.savings_usd:,.2f}** at {r.monthly_requests:,.0f} requests per month ({r.volume_source})."
        )
        lines.extend(
            f"- Case {x.case + 1} regressed from {x.incumbent:.1%} to {x.candidate:.1%}. New failing checks {x.new_failures}."
            for x in r.pairs
            if x.regression
        )
    lines.append(f"\n### Migration review · {r.changes} edits\n")
    lines.extend(f"- {n}" for n in notes(r))
    lines.extend(["\n### Rollback\n", r.inventory.rollback])
    return "\n".join(lines) + "\n"


def dashboard(r: Result, previous: Result | None = None) -> str:
    style = (
        files("modelbump.lifecycle")
        .joinpath("dashboard.css")
        .read_text(encoding="utf8")
    )
    mode = "Offline fixture" if r.mode == "fixture" else "Provider run"
    regressions = sum(p.regression for p in r.pairs)
    parts = [
        f"""<!doctype html><html lang=en><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>ModelBump · Evaluation</title><style>{style}</style>
<header><nav><b>ModelBump</b><small>{mode} &nbsp; / &nbsp; {escape(r.date)}</small></nav></header>
<main><div class=row><h1>{escape(r.incumbent.model)} → {escape(r.candidate.model)}</h1>
<span class="tag {r.recommendation}">{r.recommendation}</span></div>
<p>{r.cases} cases × {r.trials} trials per model &nbsp; · &nbsp; {r.cache_hits} cached &nbsp; · &nbsp; {r.attempts} attempts</p>"""
    ]
    if r.ci95 and r.quality_delta is not None and r.savings_usd is not None:
        lo, hi = r.ci95
        parts.append(f"""<dl><div><dt>Quality change</dt><dd>{100 * r.quality_delta:+.2f} pp</dd>
<p>95% interval &nbsp; {lo * 100:+.2f} to {hi * 100:+.2f} pp</p></div>
<div><dt>Monthly savings</dt><dd>${r.savings_usd:,.2f}</dd>
<p>{r.monthly_requests:,.0f} requests · {r.volume_source} volume</p></div>
<div><dt>Regressions</dt><dd>{regressions} / {r.cases}</dd>
<p>Up to {r.policy.max_regressions} allowed by policy</p></div></dl>
<div class=grid><section><h2>Performance</h2><div class=scroll><table>
<tr><th>Metric</th><th><i class=a></i>Incumbent</th><th><i class=b></i>Candidate</th><th class=viz>Relative</th></tr>""")
        for label, a, b, fmt in rows(r):
            scale = max(a, b, 1e-12)
            parts.append(
                f'<tr><td>{label}</td><td>{a:{fmt}}</td><td>{b:{fmt}}</td><td class=viz><div class=bar style="width:{100 * a / scale}%"></div><div class=bar style="width:{100 * b / scale}%"></div></td></tr>'
            )
        parts.append(
            "</table></div><p>Estimated calls use token counts and configured rates. Other calls use provider charges.</p></section>"
        )
    inv = r.inventory
    parts.append(
        "<section><h2>Decision evidence</h2><ul>"
        + "".join(f"<li>{escape(n)}</li>" for n in notes(r))
        + "</ul>"
    )
    parts.append(f"<hr><h2>Migration · {r.changes} edits</h2>")
    for k, v in inv.counts.items():
        parts.append(
            f"<p class=row>{escape(k.replace('_', ' ').capitalize())} <b>{v}</b></p>"
        )
    parts.append(f"<hr><h2>Rollback</h2><p>{escape(inv.rollback)}</p></section>")
    if r.pairs:
        parts.append(f"""</div><section><h2>Case breakdown</h2>
<input id=only type=checkbox> <label for=only>Regressions only ({regressions})</label>""")
        if not regressions:
            parts.append("<p class=empty>No regressions in this run.</p>")
        trials: dict[int, list] = {}
        for item in r.records:
            trials.setdefault(item.case, []).append(item)
        for pair in r.pairs:
            mark = "bad" if pair.regression else "normal"
            status = (
                "Regression"
                if pair.regression
                else "Improved"
                if pair.candidate > pair.incumbent
                else "Stable"
            )
            parts.append(f"""<details class={mark}><summary>Case {pair.case + 1:02} {"· Critical" if pair.critical else ""}
<span>{status} &nbsp; {pair.incumbent:.1%} → {pair.candidate:.1%}</span></summary>
<div class=scroll><table><tr><th>Trial</th><th>Model</th><th>Quality</th><th>ms</th><th>Failed checks</th></tr>""")
            for item in trials[pair.case]:
                parts.append(
                    f"<tr><td>{item.trial + 1}</td><td>{item.side}</td><td>{item.quality:.1%}</td><td>{item.latency_ms:.1f}</td><td>{', '.join(map(str, item.failed)) or '—'}</td></tr>"
                )
            parts.append("</table></div></details>")
        parts.append("</section>")
    if previous and previous.metrics and r.metrics:
        old, new = previous.metrics["candidate"], r.metrics["candidate"]
        parts.append(f"""<section><h2>Since {escape(previous.date)} · candidate</h2>
<p>Quality {(new.quality - old.quality) * 100:+.2f} pp · p95 {new.p95_ms - old.p95_ms:+.1f} ms · monthly cost USD {new.monthly_usd - old.monthly_usd:+,.2f}</p></section>""")
    parts.append(
        f"<footer>Run {escape(r.run_id)} · Catalog {escape(inv.catalog_date)}</footer></main></html>"
    )
    return "".join(parts)
