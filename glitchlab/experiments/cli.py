"""Work with experiments from a terminal, with no server or browser."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
from pathlib import Path

from ..engine import GraphEngine
from ..models import GraphSpec
from .artifacts import artifact_digest, artifact_listing
from .bench import Bench
from .bundle import BundleError, ExperimentBundle, read_archive, read_directory, verify_files
from .conformance import check_worker
from .inspection import inspect_graph
from .inventory import WorkerError, get_inventory
from .library import ExperimentLibrary
from .report import render_report
from .results import (
    RunComparison,
    RunResults,
    aspects,
    compare_runs,
    export_run,
    load_record,
    read_results,
    read_run_archive,
    trial_label,
)


def _load(path: Path) -> ExperimentBundle:
    files = read_directory(path) if path.is_dir() else read_archive(path.read_bytes())
    return verify_files(files)


def _print_experiment(bundle: ExperimentBundle) -> None:
    notes = bundle.manifest.annotations
    print(notes.get("title") or "Experiment")
    if notes.get("question"):
        print(notes["question"])
    print()
    for name, text in aspects(bundle).items():
        print(f"{name:16} {text}")
    print(f"{'Trials':16} {len(bundle.trials)}")
    print(f"{'Experiment':16} {bundle.digest}")
    print(f"{'Question':16} {bundle.manifest.question_digest}")


def _print_title(results: RunResults) -> None:
    print(f"{results.experiment.title}{'  [SIMULATED]' if results.run.simulated else ''}")


def _print_results(results: RunResults) -> None:
    run, experiment = results.run, results.experiment
    _print_title(results)
    print(f"{run.committed} of {run.trials} trials, {run.status}, on {run.worker_label}\n")
    for check in results.controls:
        print(f"{'ok ' if check.ok else '!! '}{check.message}")
    sites = {site.id: site.label for site in experiment.sites}
    if results.settings:
        print("\nBest settings by mean reward")
    for item in results.settings[:10]:
        where = "; ".join(
            f"{'/'.join(sites[site] for site in setting.sites)} at {setting.value:g}"
            for setting in item.settings.values()
        )
        note = "" if item.admissible else "  (over a limit)"
        if item.left_out:
            note += f"  ({item.left_out} case(s) without a verified reward)"
        print(f"  {item.mean_reward:+8.3f}  {where}  over {item.cases} case(s){note}")
    print()
    for remark in results.remarks:
        print(f"- {remark}")


def _print_comparison(comparison: RunComparison) -> None:
    for item in comparison.differences:
        print(f"{item.aspect}\n  left   {item.left}\n  right  {item.right}")
    print(
        f"{len(comparison.matched)} shared trials, {comparison.unmatched_left} only on the left, "
        f"{comparison.unmatched_right} only on the right"
    )
    for remark in comparison.remarks:
        print(f"- {remark}")


def _compile(arguments: argparse.Namespace) -> int:
    text = json.loads(arguments.graph.read_text(encoding="utf-8"))
    graph = GraphSpec.model_validate(text.get("graph", text))
    response, compiled = asyncio.run(inspect_graph(graph, GraphEngine()))
    names = [arguments.node] if arguments.node else list(compiled)
    if len(names) != 1 or names[0] not in compiled:
        for name, node in response.nodes.items():
            if node.status != "ready":
                print(f"{name}: {node.message}", file=sys.stderr)
        print("Name one finished Experiment node with --node.", file=sys.stderr)
        return 1
    result = compiled[names[0]]
    for issue in result.report.issues:
        print(f"{issue.severity}: {issue.message}", file=sys.stderr)
    if result.bundle is None:
        return 1
    output = arguments.output or Path(f"experiment-{result.bundle.digest[:12]}.zip")
    output.write_bytes(result.bundle.archive())
    print(output)
    return 0


def _run(arguments: argparse.Namespace) -> int:
    bundle = _load(arguments.payload)
    with tempfile.TemporaryDirectory() as folder:
        bench = Bench(ExperimentLibrary(Path(folder)), get_inventory())
        run_id = bench.start(bundle, arguments.worker)
        bench.wait(run_id)
        run = bench.library.run(run_id)
        _print_results(read_results(load_record(bench.library, run_id)))
        if run.message:
            print(run.message, file=sys.stderr)
        output = arguments.output or Path(f"{run_id}.zip")
        output.write_bytes(export_run(bench.library, run_id))
        print(f"\n{output}")
    return 0 if run.status == "completed" else 1


def _read(arguments: argparse.Namespace) -> int:
    archive = read_run_archive(arguments.run.read_bytes())
    results = read_results(archive.record)
    if arguments.html:
        arguments.html.write_text(render_report(results), encoding="utf-8")
        print(arguments.html)
    elif arguments.trials:
        _print_title(results)
        verdicts = archive.record.verdicts
        for receipt in archive.receipts:
            verdict = verdicts[receipt.trial_key]
            text = "" if verdict.reward is None else f"{verdict.reward:+.4f}"
            if receipt.status == "completed" and verdict.status != "verified":
                text = verdict.status
            print(
                f"{receipt.trial.index:5} {text:>10}  {trial_label(archive.bundle, receipt.trial)}"
            )
            if verdict.status == "disputed":
                for reason in verdict.reasons:
                    print(f"{'':16}  {reason}")
    else:
        _print_results(results)
    return 0


def _conform(arguments: argparse.Namespace) -> int:
    failed = False
    for finding in asyncio.run(check_worker(get_inventory().get(arguments.worker))):
        failed = failed or finding.status != "passed"
        print(f"{finding.status:8} {finding.name}{f': {finding.detail}' if finding.detail else ''}")
    return int(failed)


def _digest(arguments: argparse.Namespace) -> int:
    root = arguments.folder
    files = [path for pattern in arguments.files for path in root.glob(pattern) if path.is_file()]
    listing = artifact_listing(root, dict.fromkeys(files))
    for item in listing:
        print(f"{item['sha256']}  {item['bytes']:>14,}  {item['path']}")
    print(f"{artifact_digest(listing)}  {'':>14}  all {len(listing)} together")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Run one command."""

    parser = argparse.ArgumentParser(prog="glitchlab-experiment", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    command = commands.add_parser("compile", help="turn a saved graph into a payload")
    command.add_argument("graph", type=Path)
    command.add_argument("--node", help="the Experiment node, when there are several")
    command.add_argument("-o", "--output", type=Path)
    command.set_defaults(action=_compile)

    command = commands.add_parser("show", help="verify a payload and describe it")
    command.add_argument("payload", type=Path)
    command.set_defaults(action=lambda values: _print_experiment(_load(values.payload)) or 0)

    command = commands.add_parser("run", help="run a payload and save everything it produced")
    command.add_argument("payload", type=Path)
    command.add_argument("--worker", default="toy-float64")
    command.add_argument("-o", "--output", type=Path)
    command.set_defaults(action=_run)

    command = commands.add_parser("read", help="read an exported run")
    command.add_argument("run", type=Path)
    command.add_argument("--trials", action="store_true", help="list every trial")
    command.add_argument("--html", type=Path, help="write a page instead")
    command.set_defaults(action=_read)

    command = commands.add_parser("compare", help="compare two exported runs")
    command.add_argument("left", type=Path)
    command.add_argument("right", type=Path)
    command.set_defaults(
        action=lambda values: (
            _print_comparison(
                compare_runs(
                    *(
                        read_run_archive(path.read_bytes()).record
                        for path in (values.left, values.right)
                    )
                )
            )
            or 0
        )
    )

    command = commands.add_parser("conform", help="check a worker against the protocol")
    command.add_argument("--worker", default="toy-float64")
    command.set_defaults(action=_conform)

    command = commands.add_parser(
        "digest", help="name a checkpoint or tokenizer by the contents of its files"
    )
    command.add_argument("folder", type=Path)
    command.add_argument("files", nargs="+", help="patterns inside the folder, in quotes")
    command.set_defaults(action=_digest)

    arguments = parser.parse_args(argv)
    try:
        return arguments.action(arguments)
    except BundleError as exc:
        print("\n".join(exc.problems), file=sys.stderr)
    except (WorkerError, OSError, ValueError) as exc:
        print(exc, file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
