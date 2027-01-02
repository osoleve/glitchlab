"""A worker that is busy computing must still hear status and cancel."""

from __future__ import annotations

import base64
import io
import json
import queue
import threading
import time

import pytest

from glitchlab.experiments.canonical import sha256_hex
from glitchlab.experiments.schema import plain
from glitchlab.experiments.toy_engine import ToyEngine
from glitchlab.experiments.worker import WorkerService, serve_lines


class HeldEngine(ToyEngine):
    """A test double that computes only while ``gate`` is open."""

    def __init__(self) -> None:
        super().__init__()
        self.gate, self.entered = threading.Event(), threading.Event()
        self.gate.set()

    def run(self, *args, **options):
        self.entered.set()
        assert self.gate.wait(20), "The test never let the engine go on."
        return super().run(*args, **options)


class Line:
    """Talk to ``serve_lines`` through a pipe-like pair of queues."""

    def __init__(self, service: WorkerService) -> None:
        self.incoming: queue.Queue[str | None] = queue.Queue()
        self.replies: list[dict] = []
        self.arrived = threading.Condition()
        line = self

        class Source(io.TextIOBase):
            def __iter__(self):
                return iter(line.incoming.get, None)

        class Sink(io.TextIOBase):
            def write(self, text: str) -> int:
                with line.arrived:
                    line.replies.append(json.loads(text))
                    line.arrived.notify_all()
                return len(text)

        self.thread = threading.Thread(target=serve_lines, args=(service, Source(), Sink()))
        self.thread.start()

    def send(self, name: str, kind: str, **fields) -> None:
        self.incoming.put(json.dumps({"id": name, "type": kind, **fields}) + "\n")

    def wait(self, name: str, kind: str, timeout: float = 10) -> dict:
        def found():
            return next(
                (item for item in self.replies if (item["id"], item["type"]) == (name, kind)), None
            )

        with self.arrived:
            assert self.arrived.wait_for(found, timeout), (name, kind, self.replies[-3:])
            return found()

    def ask(self, name: str, kind: str, reply: str, **fields) -> dict:
        self.send(name, kind, **fields)
        return self.wait(name, reply, timeout=2)

    def close(self) -> None:
        self.incoming.put(None)
        self.thread.join(20)


@pytest.fixture
def engine():
    return HeldEngine()


@pytest.fixture
def line(engine, bass, compile_bundle):
    bundle = compile_bundle(bass)
    found = Line(WorkerService(engine))
    found.bundle = bundle
    for number, file in enumerate(bundle.files.values()):
        found.ask(
            f"stage-{number}",
            "stage",
            "staged",
            sha256=sha256_hex(file),
            data_base64=base64.b64encode(file).decode(),
        )
    found.ask("prepare", "prepare", "prepared", manifest=plain(bundle.manifest))
    yield found
    engine.gate.set()
    found.close()


def execute(line: Line, name: str, run_id: str) -> None:
    line.send(
        name,
        "execute",
        run_id=run_id,
        experiment_digest=line.bundle.digest,
        trial_keys=list(line.bundle.trial_by_key),
        attempt_id="a",
    )


def test_status_and_cancel_answer_while_a_step_computes(line, engine) -> None:
    line.ask(
        "open",
        "open_session",
        "session",
        session_id="s",
        experiment_digest=line.bundle.digest,
        mode="play",
    )
    trial = next(item for item in line.bundle.trials if item.condition == "edit")
    engine.gate.clear()
    engine.entered.clear()
    settings = {name: plain(item) for name, item in trial.settings.items()}
    line.send("step", "step", session_id="s", update=1, case=trial.case, settings=settings)
    assert engine.entered.wait(5)

    started = time.perf_counter()
    assert line.ask("status", "status", "status", run_id="nobody")["state"] == "unknown"
    assert line.ask("describe", "describe", "described")["worker"]
    assert time.perf_counter() - started < 1
    assert not any(item["type"] == "observation" for item in line.replies)
    engine.gate.set()
    assert line.wait("step", "observation")["update"] == 1


def test_hearing_a_cancel_is_not_the_same_as_having_stopped(line, engine) -> None:
    engine.gate.clear()
    engine.entered.clear()
    execute(line, "work", "run-1")
    assert engine.entered.wait(5)
    assert line.ask("s1", "status", "status", run_id="run-1")["state"] == "running"

    heard = line.ask("cancel", "cancel", "cancelled", run_id="run-1")
    assert heard["pending"] is True and "last_committed" not in heard
    assert line.ask("s2", "status", "status", run_id="run-1")["state"] == "cancelling"
    assert not any(item["type"] == "executed" for item in line.replies)

    engine.gate.set()
    done = line.wait("work", "executed")
    assert done["cancelled"] is True and done["committed"] == 1  # The one in progress is kept.
    after = line.ask("s3", "status", "status", run_id="run-1")
    assert after["state"] == "idle" and len(after["committed"]) == 1
    assert line.ask("again", "cancel", "cancelled", run_id="run-1")["pending"] is False

    # The old cancel does not reach work asked for later.
    execute(line, "rest", "run-1")
    done = line.wait("rest", "executed")
    assert done["cancelled"] is False and done["committed"] == len(line.bundle.trials)


def test_a_cancel_reaches_work_that_is_still_queued(line, engine) -> None:
    engine.gate.clear()
    engine.entered.clear()
    execute(line, "first", "run-1")
    assert engine.entered.wait(5)
    execute(line, "second", "run-2")
    assert line.ask("s", "status", "status", run_id="run-2")["state"] == "queued"
    assert line.ask("cancel", "cancel", "cancelled", run_id="run-2")["pending"] is True
    engine.gate.set()
    done = line.wait("second", "executed")
    assert (done["committed"], done["cancelled"]) == (0, True)
    assert line.wait("first", "executed")["committed"] == len(line.bundle.trials)
    assert not any(
        item["type"] == "trial_started" and item["id"] == "second" for item in line.replies
    )
