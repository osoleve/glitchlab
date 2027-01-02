"""Workers the operator has configured, and how to reach them."""

from __future__ import annotations

import json
import queue
import shlex
import subprocess
import threading
import uuid
from abc import ABC, abstractmethod
from collections.abc import Iterator
from functools import lru_cache
from typing import Any

from pydantic import TypeAdapter

from ..config import setting
from .canonical import canonical_json
from .schema import ModelDescriptor, TokenPiece, WorkerDescription, WorkerReply
from .toy_engine import ToyEngine
from .worker import STREAMING_REPLIES, WorkerService

REPLIES: TypeAdapter[WorkerReply] = TypeAdapter(WorkerReply)
LOCAL_LABEL = "Toy bench"


class WorkerError(RuntimeError):
    """A worker refused a request or answered outside the protocol."""

    def __init__(self, message: str, *, code: str = "", details: list[str] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.details = details or []


class WorkerUnreachableError(WorkerError):
    """The connection failed, so the outcome of any request in flight is unknown."""


class WorkerTransport(ABC):
    """Carry protocol messages to one worker."""

    name: str

    @abstractmethod
    def stream(self, message: dict[str, Any]) -> Iterator[Any]:
        """Send one request and yield each validated reply."""

    def request(self, message: dict[str, Any]) -> Any:
        """Send one request and return its last reply."""

        reply = None
        for reply in self.stream(message):  # noqa: B007 - only the final reply matters here
            pass
        if reply is None:
            raise WorkerUnreachableError(f"{self.name} closed the connection without answering.")
        return reply

    def close(self) -> None:  # noqa: B027 - most transports hold nothing to release
        """Release the connection."""


def _checked(payload: Any, name: str) -> Any:
    try:
        reply = REPLIES.validate_python(payload)
    except ValueError as exc:
        raise WorkerError(f"{name} sent a reply outside protocol version 1.") from exc
    if reply.type == "error":
        raise WorkerError(reply.message, code=reply.code, details=reply.details)
    return reply


class LocalTransport(WorkerTransport):
    """A worker in this process. Messages still pass through JSON text."""

    def __init__(self, name: str, service: WorkerService) -> None:
        self.name = name
        self.service = service

    def stream(self, message: dict[str, Any]) -> Iterator[Any]:
        """Hand the message to the service, exactly as if it had crossed a wire."""

        for reply in self.service.handle(json.loads(canonical_json(message))):
            yield _checked(json.loads(canonical_json(reply)), self.name)


class ProcessTransport(WorkerTransport):
    """A worker behind a command that speaks newline-delimited JSON, such as SSH."""

    def __init__(self, name: str, command: list[str], *, timeout: float = 120) -> None:
        self.name = name
        self.command = command
        self.timeout = timeout
        self._lock = threading.Lock()
        self._process: subprocess.Popen[str] | None = None
        self._waiting: dict[str, queue.Queue[dict[str, Any] | None]] = {}

    def _connect(self) -> subprocess.Popen[str]:
        if self._process is not None and self._process.poll() is None:
            return self._process
        try:
            process = subprocess.Popen(  # noqa: S603 - the operator configured this command
                self.command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                text=True,
                encoding="utf-8",
            )
        except OSError as exc:
            raise WorkerUnreachableError(f"{self.name} could not be started: {exc}") from exc
        self._process = process
        threading.Thread(target=self._listen, args=(process,), daemon=True).start()
        return process

    def _listen(self, process: subprocess.Popen[str]) -> None:
        assert process.stdout is not None
        for line in process.stdout:
            try:
                payload = json.loads(line)
            except ValueError:
                continue
            if isinstance(payload, dict):
                with self._lock:
                    waiting = self._waiting.get(str(payload.get("id", "")))
                if waiting is not None:
                    waiting.put(payload)
        with self._lock:
            if self._process is process:
                self._process = None
                for waiting in self._waiting.values():
                    waiting.put(None)

    def stream(self, message: dict[str, Any]) -> Iterator[Any]:
        """Send one request and yield replies until it is finished."""

        request_id = uuid.uuid4().hex
        replies: queue.Queue[dict[str, Any] | None] = queue.Queue()
        try:
            with self._lock:
                process = self._connect()
                self._waiting[request_id] = replies
                assert process.stdin is not None
                try:
                    process.stdin.write(canonical_json({**message, "id": request_id}) + "\n")
                    process.stdin.flush()
                except OSError as exc:
                    raise WorkerUnreachableError(f"{self.name} disconnected.") from exc
            while True:
                try:
                    payload = replies.get(timeout=self.timeout)
                except queue.Empty as exc:
                    raise WorkerUnreachableError(
                        f"{self.name} has not answered for {self.timeout:g} seconds."
                    ) from exc
                if payload is None:
                    raise WorkerUnreachableError(f"{self.name} disconnected.")
                yield _checked(payload, self.name)
                if payload.get("type") not in STREAMING_REPLIES:
                    return
        finally:
            with self._lock:
                self._waiting.pop(request_id, None)

    def close(self) -> None:
        """End the worker process this transport started."""

        with self._lock:
            process, self._process = self._process, None
        if process is not None:
            process.terminate()
            process.wait(timeout=10)


class WorkerInventory:
    """Every configured worker, with descriptions cached after first contact."""

    def __init__(self, transports: list[WorkerTransport]) -> None:
        self.transports = {transport.name: transport for transport in transports}
        self._described: dict[str, WorkerDescription] = {}
        self._tokens: dict[tuple[str, str, str], list[TokenPiece]] = {}

    def get(self, name: str) -> WorkerTransport:
        """Return one worker by its configured name."""

        transport = self.transports.get(name)
        if transport is None:
            raise WorkerError(f"No worker named {name!r} is configured.", code="unknown_worker")
        return transport

    def describe(self, name: str, *, refresh: bool = False) -> WorkerDescription:
        """Ask a worker what it is, or reuse its last answer."""

        if refresh or name not in self._described:
            self._described[name] = self.get(name).request({"type": "describe"}).worker
        return self._described[name]

    def reachable(self, *, refresh: bool = False) -> dict[str, WorkerDescription | WorkerError]:
        """Describe every worker, keeping the reason for any that cannot be reached."""

        result: dict[str, WorkerDescription | WorkerError] = {}
        for name in self.transports:
            try:
                result[name] = self.describe(name, refresh=refresh)
            except WorkerError as exc:
                result[name] = exc
        return result

    def models(self) -> list[ModelDescriptor]:
        """List each installed model once, by reference and checkpoint."""

        found: dict[tuple[str, str], ModelDescriptor] = {}
        for description in self.reachable().values():
            if isinstance(description, WorkerDescription):
                for model in description.models:
                    found.setdefault((model.ref, model.checkpoint_digest), model)
        return list(found.values())

    def model(self, ref: str) -> ModelDescriptor:
        """Find a model any worker offers."""

        models = self.models()
        match = next((model for model in models if model.ref == ref), None)
        if match is None:
            known = ", ".join(model.ref for model in models) or "none"
            raise ValueError(f"No worker offers a model named {ref!r}. Available: {known}.")
        return match

    def tokenize(self, descriptor: ModelDescriptor, texts: list[str]) -> list[list[TokenPiece]]:
        """Split texts with the model's own tokenizer."""

        def key(text: str) -> tuple[str, str, str]:
            return descriptor.ref, descriptor.tokenizer_digest, text

        missing = [text for text in dict.fromkeys(texts) if key(text) not in self._tokens]
        if missing:
            for name, description in self.reachable().items():
                if isinstance(description, WorkerDescription) and any(
                    model.ref == descriptor.ref
                    and model.tokenizer_digest == descriptor.tokenizer_digest
                    for model in description.models
                ):
                    reply = self.get(name).request(
                        {"type": "tokenize", "model": descriptor.ref, "texts": missing}
                    )
                    if len(self._tokens) > 50_000:
                        self._tokens.clear()
                    self._tokens.update(
                        (key(text), pieces)
                        for text, pieces in zip(missing, reply.pieces, strict=True)
                    )
                    break
            else:
                raise ValueError(f"No reachable worker can tokenize for {descriptor.ref!r}.")
        return [self._tokens[key(text)] for text in texts]


def configured_transports() -> list[WorkerTransport]:
    """Build the local toy workers plus any the operator listed.

    ``GLITCHLAB_EXPERIMENT_WORKERS`` holds ``name=command`` entries separated by semicolons.
    Only the operator sets it. Nothing in a graph or a bundle can add a worker.
    """

    latency = float(setting("TOY_LATENCY_MS", "0") or 0)
    transports: list[WorkerTransport] = [
        LocalTransport(
            "toy-float64",
            WorkerService(ToyEngine(label=f"{LOCAL_LABEL} · float64", latency_ms=latency)),
        ),
        LocalTransport(
            "toy-float32",
            WorkerService(
                ToyEngine(
                    worker_id="toy-float32",
                    label=f"{LOCAL_LABEL} · float32",
                    precision="float32",
                    latency_ms=latency,
                )
            ),
        ),
    ]
    for entry in setting("EXPERIMENT_WORKERS").split(";"):
        if not entry.strip():
            continue
        name, separator, command = entry.partition("=")
        if not separator or not name.strip() or not command.strip():
            raise ValueError("GLITCHLAB_EXPERIMENT_WORKERS entries must look like name=command.")
        transports.append(ProcessTransport(name.strip(), shlex.split(command)))
    return transports


# Two inventories would each start their own copy of every worker process.
_inventory_lock = threading.Lock()


@lru_cache(maxsize=1)
def _shared_inventory() -> WorkerInventory:
    return WorkerInventory(configured_transports())


def get_inventory() -> WorkerInventory:
    """Return the shared inventory for this server."""

    with _inventory_lock:
        return _shared_inventory()
