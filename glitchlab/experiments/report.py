"""A results page that opens in any browser, with no scripts and nothing to download."""

from __future__ import annotations

from html import escape

from .results import RunResults, TrialRow

STYLE = """
:root{color-scheme:light dark;--ink:#1d2330;--dim:#5b6475;--line:#d9dee8;--page:#fff;--mark:#2463c9;
--good:#1c7a45;--bad:#b3372f;--band:#f4f6fa}
@media(prefers-color-scheme:dark){:root{--ink:#e7ebf3;--dim:#9aa5b8;--line:#333c4c;--page:#12161e;
--mark:#7fb0ff;--good:#67cf95;--bad:#ff9087;--band:#1a202b}}
body{font:15px/1.5 system-ui,sans-serif;color:var(--ink);background:var(--page);max-width:62rem;
margin:2rem auto;padding:0 1.25rem}h1{font-size:1.5rem;margin:0 0 .25rem}h2{font-size:1.05rem;
margin:2rem 0 .5rem}p{margin:.35rem 0;max-width:44rem}.dim{color:var(--dim)}
.banner{border:1px solid var(--mark);border-radius:.4rem;padding:.5rem .8rem;margin:1rem 0}
.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}
th,td{text-align:left;padding:.35rem .6rem;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--dim);font-weight:500}td.n,th.n{text-align:right}tr.best{background:var(--band)}
.disputed{text-decoration:line-through}.good{color:var(--good)}.bad{color:var(--bad)}code{font-size:.85em;word-break:break-all}
"""


def _number(value: float | None) -> str:
    return "–" if value is None else f"{value:+.3f}"


def _where(row: TrialRow, sites: dict[str, str]) -> str:
    return "; ".join(
        f"{', '.join(sites[site] for site in setting.sites)} at {setting.value:g}"
        for setting in row.settings.values()
    )


def render_report(results: RunResults) -> str:
    """Write one self-contained page. Long runs list their first 500 trials."""

    run, experiment = results.run, results.experiment
    sites = {site.id: site.label for site in experiment.sites}
    cases = {case.id: case for case in experiment.cases}
    best = results.settings[0].trials if results.settings else []
    conditions = {
        "untouched": "Untouched",
        "self_patch": "Self-patch",
        "edit": "Edit",
        "random_direction": "Random edit",
    }
    names = list(experiment.outcomes.items())
    head = "".join(
        f'<th class="n">{escape(label)}</th>' for label in [*(name for _, name in names), "Reward"]
    )
    body = []
    for row in results.rows[:500]:
        values = "".join(
            f'<td class="n">{_number(row.outcomes.get(identifier))}</td>' for identifier, _ in names
        )
        reward = _number(row.reward)
        problem = row.error or ("" if row.status == "completed" else row.status)
        verdict = row.verdict
        if verdict and verdict.status != "verified":
            reward = f"{verdict.status}, left out"
            problem = " ".join(verdict.reasons)
        elif not row.admissible:
            reward += " (over a limit)"
        body.append(
            f'<tr class="{"best" if row.index in best else ""}"><td class="n">{row.index}</td>'
            f"<td>{escape(cases[row.case].target)}</td><td>{conditions[row.condition]}</td>"
            f"<td>{escape(_where(row, sites))}</td>{values}<td class='n'>{reward}</td>"
            f"<td>{escape(problem)}</td></tr>"
        )
    baselines = "".join(
        f"<tr><td>{escape(text)}</td><td>{which}</td>"
        + "".join(
            f'<td class="n">{scores.outcomes[identifier]:+.3f} '
            f"({scores.probabilities[identifier]:.1%})</td>"
            for identifier, _ in names
        )
        + "</tr>"
        for case_id, baseline in results.baselines.items()
        for text, which, scores in (
            (cases[case_id].target, "Target", baseline.before),
            (cases[case_id].source or "", "Source", baseline.source),
        )
        if scores is not None
    )
    controls = "".join(
        f'<p class="{"good" if check.ok else "bad"}">{escape(check.message)}</p>'
        for check in results.controls
    )
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(experiment.title)}</title><style>{STYLE}</style></head><body>
<h1>{escape(experiment.title)}</h1><p>{escape(experiment.question)}</p>
{'<p class="banner"><strong>Simulated.</strong> A small toy network produced these numbers. They say nothing about a real language model.</p>' if run.simulated else ""}
<p class="dim">{run.committed} of {run.trials} trials, {escape(run.status)}, on {escape(run.worker_label)}.
Started {escape(run.created_at[:19].replace("T", " "))} UTC.</p>
<h2>What was asked</h2><div class="scroll"><table>{"".join(f"<tr><th>{escape(name)}</th><td>{escape(text)}</td></tr>" for name, text in experiment.aspects.items())}</table></div>
<h2>Untouched scores</h2><div class="scroll"><table><tr><th>Input</th><th>Role</th>{"".join(f'<th class="n">{escape(name)}</th>' for _, name in names)}</tr>{baselines}</table></div>
<h2>Controls</h2>{controls or '<p class="dim">This run collected no controls.</p>'}
<h2>Trials</h2><div class="scroll"><table><tr><th class="n">#</th><th>Target</th><th>Condition</th><th>Where</th>{head}<th></th></tr>{"".join(body)}</table></div>
{f'<p class="dim">{len(results.rows) - 500:,} more trials are in receipts.jsonl.</p>' if len(results.rows) > 500 else ""}
<h2>Reading this</h2>{"".join(f"<p>{escape(remark)}</p>" for remark in results.remarks)}
<h2>Identity</h2><p class="dim">Run <code>{escape(run.id)}</code><br>Experiment <code>{experiment.digest}</code><br>Question <code>{experiment.question_digest}</code></p>
</body></html>"""  # noqa: E501
