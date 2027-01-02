"""Durable local records: immutable bundles, runs, receipts, evidence and live sessions."""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

from .bundle import ExperimentBundle, read_archive, verify_files
from .canonical import canonical_json, sha256_hex
from .evidence import returned_bytes
from .schema import Receipt, plain

RunStatus = Literal[
    "queued",
    "running",
    "stopping",
    "completed",
    "interrupted",
    "stopped",
    "over_evidence_limit",
    "failed",
]
#: A run in one of these has something driving it.
LIVE_STATUSES = frozenset({"queued", "running", "stopping"})
SCHEMA = """
CREATE TABLE IF NOT EXISTS experiments (
    digest TEXT PRIMARY KEY, question_digest TEXT NOT NULL, title TEXT NOT NULL,
    question TEXT NOT NULL, created_at TEXT NOT NULL, trials INTEGER NOT NULL,
    origin TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, experiment_digest TEXT NOT NULL REFERENCES experiments(digest),
    worker TEXT NOT NULL, worker_description TEXT NOT NULL, status TEXT NOT NULL,
    simulated INTEGER NOT NULL, created_at TEXT NOT NULL, finished_at TEXT,
    graph_digest TEXT, graph TEXT, node_id TEXT, message TEXT NOT NULL DEFAULT '',
    owner TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS receipts (
    run_id TEXT NOT NULL REFERENCES runs(id), trial_key TEXT NOT NULL,
    trial_index INTEGER NOT NULL, result_sha256 TEXT NOT NULL, status TEXT NOT NULL,
    committed_at TEXT NOT NULL, body TEXT NOT NULL, PRIMARY KEY (run_id, trial_key)
);
CREATE TABLE IF NOT EXISTS conflicts (
    run_id TEXT NOT NULL, trial_key TEXT NOT NULL, received_at TEXT NOT NULL, body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    run_id TEXT NOT NULL, sequence INTEGER NOT NULL, at TEXT NOT NULL, type TEXT NOT NULL,
    detail TEXT NOT NULL, PRIMARY KEY (run_id, sequence)
);
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY, experiment_digest TEXT NOT NULL REFERENCES experiments(digest),
    worker TEXT NOT NULL, mode TEXT NOT NULL, simulated INTEGER NOT NULL,
    opened_at TEXT NOT NULL, parent TEXT
);
CREATE TABLE IF NOT EXISTS steps (
    session_id TEXT NOT NULL REFERENCES sessions(id), step INTEGER NOT NULL, at TEXT NOT NULL,
    actor TEXT NOT NULL, action TEXT NOT NULL, observation TEXT, error TEXT,
    PRIMARY KEY (session_id, step)
);
CREATE TABLE IF NOT EXISTS disputes (
    run_id TEXT NOT NULL, trial_key TEXT NOT NULL, kind TEXT NOT NULL, reason TEXT NOT NULL,
    PRIMARY KEY (run_id, trial_key, reason)
);
CREATE TABLE IF NOT EXISTS evidence_use (
    run_id TEXT NOT NULL, trial_key TEXT NOT NULL, bytes INTEGER NOT NULL,
    PRIMARY KEY (run_id, trial_key)
);
INSERT OR IGNORE INTO evidence_use
    SELECT run_id, trial_key, COALESCE(
        (SELECT SUM(json_extract(value, '$.bytes')) FROM json_each(body, '$.evidence')), 0
    ) FROM receipts
    WHERE NOT EXISTS (
        SELECT 1 FROM evidence_use AS known
        WHERE known.run_id = receipts.run_id AND known.trial_key = receipts.trial_key
    );
"""


class EvidenceLimitError(ValueError):
    """Keeping one more result would pass the run's evidence limit."""


def now() -> str:
    """Return the current time in UTC."""

    return datetime.now(UTC).isoformat()


class RunSummary(BaseModel):
    """One run as shown in a list."""

    id: str
    experiment_digest: str
    question_digest: str
    title: str
    question: str
    worker: str
    worker_label: str
    status: RunStatus
    simulated: bool
    created_at: str
    finished_at: str | None
    trials: int
    committed: int
    failed: int
    unscorable: int = 0
    conflicts: int
    disputed: int = 0
    evidence_bytes: int = 0
    evidence_missing: int = 0
    message: str
    has_graph: bool


class RunEventRecord(BaseModel):
    """One line of a run's history."""

    sequence: int
    at: str
    type: str
    detail: dict[str, Any]


class SessionSummary(BaseModel):
    """One live session as shown in a list."""

    id: str
    experiment_digest: str
    question_digest: str
    title: str
    worker: str
    mode: Literal["play", "evaluate"]
    simulated: bool
    opened_at: str
    parent: str | None
    steps: int


class ExperimentLibrary:
    """Own every experiment record under one state folder."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.bundles = root / "bundles"
        self.evidence = root / "evidence"
        for folder in (root, self.bundles, self.evidence):
            folder.mkdir(parents=True, exist_ok=True)
        self.owner = f"{os.getpid()}:{uuid.uuid4().hex}"
        with self._database() as database:
            database.executescript(SCHEMA)
        self._release_abandoned_runs()

    @contextmanager
    def _database(self) -> Iterator[sqlite3.Connection]:
        database = sqlite3.connect(self.root / "ledger.sqlite3", timeout=30)
        database.row_factory = sqlite3.Row
        try:
            database.execute("PRAGMA journal_mode=WAL")
            database.execute("PRAGMA foreign_keys=ON")
            with database:
                yield database
        finally:
            database.close()

    def _release_abandoned_runs(self) -> None:
        """Mark runs interrupted when the process that was driving them has gone."""

        with self._database() as database:
            rows = database.execute(
                "SELECT id, owner FROM runs WHERE status IN ('queued', 'running', 'stopping')"
            ).fetchall()
        for row in rows:
            if row["owner"] != self.owner and not _process_alive(row["owner"]):
                self.set_status(
                    row["id"], "interrupted", "Glitchlab closed while this run was going."
                )

    # --- immutable files -------------------------------------------------------------

    @staticmethod
    def _write_once(path: Path, payload: bytes) -> None:
        if path.exists():
            return
        temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        temporary.write_bytes(payload)
        temporary.replace(path)

    def add_bundle(self, bundle: ExperimentBundle, *, origin: str = "canvas") -> None:
        """Store an experiment under its digest. Storing it again changes nothing."""

        self._write_once(self.bundles / f"{bundle.digest}.zip", bundle.archive())
        notes = bundle.manifest.annotations
        with self._database() as database:
            database.execute(
                "INSERT OR IGNORE INTO experiments VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    bundle.digest,
                    bundle.manifest.question_digest,
                    str(notes.get("title", "")) or "Experiment",
                    str(notes.get("question", "")),
                    now(),
                    len(bundle.trials),
                    origin,
                ),
            )

    def bundle(self, digest: str) -> ExperimentBundle:
        """Load and re-verify a stored experiment."""

        path = self._digest_path(self.bundles, digest, ".zip")
        if not path.is_file():
            raise KeyError(f"No stored experiment has the digest {digest}.")
        return verify_files(read_archive(path.read_bytes()))

    @staticmethod
    def _digest_path(folder: Path, digest: str, suffix: str = "") -> Path:
        if len(digest) != 64 or set(digest) - set("0123456789abcdef"):
            raise KeyError("That is not a digest.")
        return folder / f"{digest}{suffix}"

    def add_evidence(self, digest: str, payload: bytes) -> None:
        """Store one array under its digest."""

        if sha256_hex(payload) != digest:
            raise ValueError("The evidence does not match its digest.")
        self._write_once(self._digest_path(self.evidence, digest), payload)

    def has_evidence(self, digest: str) -> bool:
        """Say whether an array has been collected."""

        return self._digest_path(self.evidence, digest).is_file()

    def read_evidence(self, digest: str) -> bytes:
        """Read one collected array."""

        path = self._digest_path(self.evidence, digest)
        if not path.is_file():
            raise KeyError("That array was not collected.")
        return path.read_bytes()

    # --- runs ------------------------------------------------------------------------

    def create_run(
        self,
        bundle: ExperimentBundle,
        *,
        worker: str,
        worker_description: dict[str, Any],
        graph: dict[str, Any] | None = None,
        graph_digest: str | None = None,
        node_id: str | None = None,
        run_id: str | None = None,
        status: RunStatus = "queued",
        created_at: str | None = None,
    ) -> str:
        """Record a new run before any work starts."""

        run_id = run_id or f"run-{uuid.uuid4().hex[:16]}"
        with self._database() as database:
            database.execute(
                "INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, '', ?)",
                (
                    run_id,
                    bundle.digest,
                    worker,
                    json.dumps(worker_description),
                    status,
                    int(bool(worker_description.get("simulated"))),
                    created_at or now(),
                    graph_digest,
                    json.dumps(graph) if graph is not None else None,
                    node_id,
                    self.owner,
                ),
            )
        return run_id

    def set_status(
        self, run_id: str, status: RunStatus, message: str = "", *, finished_at: str | None = None
    ) -> None:
        """Change a run's state and note it in the history."""

        finished = None if status in LIVE_STATUSES else finished_at or now()
        with self._database() as database:
            database.execute(
                "UPDATE runs SET status = ?, message = ?, finished_at = ?, owner = ? WHERE id = ?",
                (status, message, finished, self.owner, run_id),
            )
        self.add_event(run_id, status, {"message": message} if message else {})

    def request_stop(self, run_id: str) -> None:
        """Note that a stop was asked for, unless the run has ended in the meantime."""

        with self._database() as database:
            changed = database.execute(
                "UPDATE runs SET status = 'stopping' "
                "WHERE id = ? AND status IN ('queued', 'running')",
                (run_id,),
            ).rowcount
        if changed:
            self.add_event(run_id, "stopping", {})

    def add_event(self, run_id: str, kind: str, detail: dict[str, Any]) -> None:
        """Append to a run's history."""

        with self._database() as database:
            database.execute(
                "INSERT INTO events SELECT ?, COALESCE(MAX(sequence), 0) + 1, ?, ?, ? "
                "FROM events WHERE run_id = ?",
                (run_id, now(), kind, json.dumps(detail), run_id),
            )

    def events(self, run_id: str) -> list[RunEventRecord]:
        """Read a run's history."""

        with self._database() as database:
            rows = database.execute(
                "SELECT * FROM events WHERE run_id = ? ORDER BY sequence", (run_id,)
            ).fetchall()
        return [
            RunEventRecord(
                sequence=row["sequence"],
                at=row["at"],
                type=row["type"],
                detail=json.loads(row["detail"]),
            )
            for row in rows
        ]

    def runs(self, *, run_id: str | None = None, limit: int = 200) -> list[RunSummary]:
        """List runs, newest first."""

        with self._database() as database:
            rows = database.execute(
                f"""
                SELECT runs.*, title, question, question_digest, trials,
                    (SELECT COUNT(*) FROM receipts WHERE run_id = runs.id) AS committed,
                    (SELECT COUNT(*) FROM receipts
                        WHERE run_id = runs.id AND receipts.status = 'failed') AS failed,
                    (SELECT COUNT(*) FROM receipts
                        WHERE run_id = runs.id AND receipts.status = 'unscorable') AS unscorable,
                    (SELECT COUNT(DISTINCT trial_key) FROM disputes
                        WHERE run_id = runs.id) AS disputed,
                    (SELECT COALESCE(SUM(bytes), 0) FROM evidence_use
                        WHERE run_id = runs.id) AS evidence_bytes,
                    (SELECT COUNT(*) FROM events
                        WHERE run_id = runs.id AND type = 'evidence_missing') AS evidence_missing,
                    (SELECT COUNT(*) FROM conflicts WHERE run_id = runs.id) AS conflicts
                FROM runs JOIN experiments ON digest = experiment_digest
                {"WHERE runs.id = ?" if run_id else ""}
                ORDER BY created_at DESC, runs.rowid DESC LIMIT ?
                """,  # noqa: S608 - only a fixed clause is interpolated
                (run_id, limit) if run_id else (limit,),
            ).fetchall()
        return [
            RunSummary(
                **{
                    name: row[name]
                    for name in (
                        "id",
                        "experiment_digest",
                        "question_digest",
                        "title",
                        "question",
                        "worker",
                        "status",
                        "created_at",
                        "finished_at",
                        "trials",
                        "committed",
                        "failed",
                        "unscorable",
                        "conflicts",
                        "disputed",
                        "evidence_bytes",
                        "evidence_missing",
                        "message",
                    )
                },
                worker_label=json.loads(row["worker_description"]).get("label", row["worker"]),
                simulated=bool(row["simulated"]),
                has_graph=row["graph"] is not None,
            )
            for row in rows
        ]

    def run(self, run_id: str) -> RunSummary:
        """Return one run."""

        found = self.runs(run_id=run_id, limit=1)
        if not found:
            raise KeyError(f"No run is named {run_id!r}.")
        return found[0]

    def run_source(self, run_id: str) -> dict[str, Any]:
        """Return the graph a run came from and the worker that ran it."""

        with self._database() as database:
            row = database.execute(
                "SELECT graph, graph_digest, node_id, worker_description FROM runs WHERE id = ?",
                (run_id,),
            ).fetchone()
        if row is None:
            raise KeyError(f"No run is named {run_id!r}.")
        return {
            "graph": json.loads(row["graph"]) if row["graph"] else None,
            "graph_digest": row["graph_digest"],
            "node_id": row["node_id"],
            "worker": json.loads(row["worker_description"]),
        }

    # --- receipts --------------------------------------------------------------------

    def commit(
        self, receipt: Receipt, *, evidence_limit: int | None = None
    ) -> Literal["new", "duplicate", "conflict"]:
        """Store a receipt once. A different result for the same trial is kept as a conflict.

        The evidence total is read and extended inside one write transaction, so work arriving
        from several places at once cannot pass the limit together.
        """

        body = canonical_json(plain(receipt))
        with self._database() as database:
            database.execute("BEGIN IMMEDIATE")
            known = database.execute(
                "SELECT result_sha256 FROM receipts WHERE run_id = ? AND trial_key = ?",
                (receipt.run_id, receipt.trial_key),
            ).fetchone()
            if known is None:
                size = returned_bytes(receipt)
                used = database.execute(
                    "SELECT COALESCE(SUM(bytes), 0) FROM evidence_use WHERE run_id = ?",
                    (receipt.run_id,),
                ).fetchone()[0]
                if evidence_limit is not None and size and used + size > evidence_limit:
                    raise EvidenceLimitError(
                        f"Trial {receipt.trial.index} would pass the evidence limit."
                    )
                database.execute(
                    "INSERT INTO evidence_use VALUES (?, ?, ?)",
                    (receipt.run_id, receipt.trial_key, size),
                )
                database.execute(
                    "INSERT INTO receipts VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        receipt.run_id,
                        receipt.trial_key,
                        receipt.trial.index,
                        receipt.result_sha256,
                        receipt.status,
                        now(),
                        body,
                    ),
                )
                return "new"
            if known["result_sha256"] == receipt.result_sha256:
                return "duplicate"
            seen = database.execute(
                "SELECT body FROM conflicts WHERE run_id = ? AND trial_key = ?",
                (receipt.run_id, receipt.trial_key),
            ).fetchall()
            if any(
                json.loads(row["body"])["result_sha256"] == receipt.result_sha256 for row in seen
            ):
                return "conflict"
            database.execute(
                "INSERT INTO conflicts VALUES (?, ?, ?, ?)",
                (receipt.run_id, receipt.trial_key, now(), body),
            )
            return "conflict"

    def add_dispute(
        self,
        run_id: str,
        trial_key: str,
        kind: Literal["score", "measurements"],
        reasons: Iterable[str],
    ) -> None:
        """Remember why a stored result is in doubt.

        Doubts about a score are worked out again on every read, and kept here only to be counted.
        Doubts about measurements may rest on arrays or receipts that an archive leaves out.
        """

        with self._database() as database:
            database.executemany(
                "INSERT OR IGNORE INTO disputes VALUES (?, ?, ?, ?)",
                [(run_id, trial_key, kind, reason) for reason in reasons],
            )

    def disputes(self, run_id: str) -> dict[str, list[str]]:
        """Read the recorded doubts about measurements, by trial key."""

        with self._database() as database:
            rows = database.execute(
                "SELECT trial_key, reason FROM disputes "
                "WHERE run_id = ? AND kind = 'measurements' ORDER BY rowid",
                (run_id,),
            ).fetchall()
        found: dict[str, list[str]] = {}
        for row in rows:
            found.setdefault(row["trial_key"], []).append(row["reason"])
        return found

    def restore_events(self, run_id: str, events: Iterable[RunEventRecord]) -> None:
        """Bring back the history an imported run already had."""

        with self._database() as database:
            database.executemany(
                "INSERT OR IGNORE INTO events VALUES (?, ?, ?, ?, ?)",
                [
                    (run_id, item.sequence, item.at, item.type, json.dumps(item.detail))
                    for item in events
                ],
            )

    def receipts(self, run_id: str) -> list[Receipt]:
        """Read every committed receipt in trial order."""

        with self._database() as database:
            rows = database.execute(
                "SELECT body FROM receipts WHERE run_id = ? ORDER BY trial_index", (run_id,)
            ).fetchall()
        return [Receipt.model_validate_json(row["body"]) for row in rows]

    def receipt(self, run_id: str, trial_index: int) -> Receipt:
        """Read one receipt."""

        with self._database() as database:
            row = database.execute(
                "SELECT body FROM receipts WHERE run_id = ? AND trial_index = ?",
                (run_id, trial_index),
            ).fetchone()
        if row is None:
            raise KeyError("That trial has no result yet.")
        return Receipt.model_validate_json(row["body"])

    def committed_keys(self, run_id: str) -> set[str]:
        """Return the trial keys that already have a result."""

        with self._database() as database:
            rows = database.execute(
                "SELECT trial_key FROM receipts WHERE run_id = ?", (run_id,)
            ).fetchall()
        return {row["trial_key"] for row in rows}

    def conflicts(self, run_id: str) -> list[Receipt]:
        """Read results that disagreed with one already committed."""

        with self._database() as database:
            rows = database.execute(
                "SELECT body FROM conflicts WHERE run_id = ? ORDER BY rowid", (run_id,)
            ).fetchall()
        return [Receipt.model_validate_json(row["body"]) for row in rows]

    # --- live sessions ---------------------------------------------------------------

    def create_session(
        self,
        bundle: ExperimentBundle,
        *,
        worker: str,
        mode: str,
        simulated: bool,
        parent: str | None = None,
    ) -> str:
        """Record a new live session."""

        session_id = f"session-{uuid.uuid4().hex[:16]}"
        with self._database() as database:
            database.execute(
                "INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?, ?)",
                (session_id, bundle.digest, worker, mode, int(simulated), now(), parent),
            )
        return session_id

    def add_step(
        self,
        session_id: str,
        step: int,
        *,
        actor: str,
        action: dict[str, Any],
        observation: dict[str, Any] | None,
        error: str | None,
    ) -> str:
        """Record one action and what came back."""

        at = now()
        with self._database() as database:
            database.execute(
                "INSERT INTO steps VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    session_id,
                    step,
                    at,
                    actor,
                    json.dumps(action),
                    json.dumps(observation) if observation is not None else None,
                    error,
                ),
            )
        return at

    def steps(self, session_id: str) -> list[dict[str, Any]]:
        """Read a session's recorded actions in order."""

        with self._database() as database:
            rows = database.execute(
                "SELECT * FROM steps WHERE session_id = ? ORDER BY step", (session_id,)
            ).fetchall()
        return [
            {
                "step": row["step"],
                "at": row["at"],
                "actor": row["actor"],
                "action": json.loads(row["action"]),
                "observation": json.loads(row["observation"]) if row["observation"] else None,
                "error": row["error"],
            }
            for row in rows
        ]

    def sessions(
        self, *, session_id: str | None = None, experiment_digest: str | None = None
    ) -> list[SessionSummary]:
        """List live sessions, newest first."""

        clause, values = "", ()
        if session_id:
            clause, values = "WHERE sessions.id = ?", (session_id,)
        elif experiment_digest:
            clause, values = "WHERE experiment_digest = ?", (experiment_digest,)
        with self._database() as database:
            rows = database.execute(
                f"""
                SELECT sessions.*, title, question_digest,
                    (SELECT COUNT(*) FROM steps WHERE session_id = sessions.id) AS steps
                FROM sessions JOIN experiments ON digest = experiment_digest
                {clause} ORDER BY opened_at DESC, sessions.rowid DESC LIMIT 200
                """,  # noqa: S608 - only fixed clauses are interpolated
                values,
            ).fetchall()
        return [
            SessionSummary(**{name: row[name] for name in SessionSummary.model_fields})
            for row in rows
        ]

    def session(self, session_id: str) -> SessionSummary:
        """Return one live session."""

        found = self.sessions(session_id=session_id)
        if not found:
            raise KeyError(f"No session is named {session_id!r}.")
        return found[0]

    def evaluations(self, question_digest: str) -> int:
        """Count how often a question's held-out cases have been opened."""

        with self._database() as database:
            return database.execute(
                "SELECT COUNT(*) FROM sessions JOIN experiments ON digest = experiment_digest "
                "WHERE mode = 'evaluate' AND question_digest = ?",
                (question_digest,),
            ).fetchone()[0]


def _process_alive(owner: str) -> bool:
    """Check whether another process that owned a run still exists."""

    process, _, _ = owner.partition(":")
    if not process.isdigit() or int(process) == os.getpid():
        return False
    try:
        os.kill(int(process), 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True
