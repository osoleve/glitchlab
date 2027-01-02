"""The portable experiment payload and worker messages, as strict declarative models."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

FORMAT_NAME = "activation-experiment"
FORMAT_VERSION = 1
PROTOCOL_VERSION = 1

Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Identifier = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")]
TokenId = Annotated[int, Field(ge=0, lt=2**32)]
Seed = Annotated[int, Field(ge=0, lt=2**53)]

EditOperation = Literal["interpolate", "add_direction", "attenuate"]
Split = Literal["search", "held_out", "reference"]
Condition = Literal["untouched", "self_patch", "edit", "random_direction"]
Quantity = Literal[
    "edit_cost",
    "edit_norm",
    "total_drift",
    "unrelated_drift",
    "outside_probability",
]
Retention = Literal["scores", "vectors", "distributions"]


class Strict(BaseModel):
    """Reject unknown fields and nonfinite numbers everywhere in the contract."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


# --- cases.jsonl -----------------------------------------------------------------------


class CaseInput(Strict):
    """One exact model input. ``text`` is for readers; workers use ``token_ids``."""

    text: str
    token_ids: list[TokenId] = Field(min_length=1)
    token_sha256: Digest


class AnchorPosition(Strict):
    """One resolved token position, with the token expected to be there."""

    index: int = Field(ge=0)
    token_id: TokenId


class AnchorResolution(Strict):
    """Where an anchor lands in each of a case's inputs."""

    target: AnchorPosition
    source: AnchorPosition | None = None


class Case(Strict):
    """A target input, an optional paired source, and where each anchor lands."""

    id: Identifier
    split: Split
    family: str = ""
    target: CaseInput
    source: CaseInput | None = None
    anchors: dict[Identifier, AnchorResolution] = Field(default_factory=dict)
    metadata: dict[str, str | int | float | bool | None] = Field(default_factory=dict)


# --- plan.json -------------------------------------------------------------------------


class ModelRequirement(Strict):
    """What the worker must have installed before it may run a trial."""

    ref: str
    checkpoint_digest: Digest
    tokenizer_digest: Digest
    width: int = Field(ge=1)
    vocabulary_size: int = Field(ge=1)
    vocabulary: Literal["full"] = "full"
    prompt_template: Literal["none"] = "none"


class AnchorRule(Strict):
    """How each case's position was chosen, kept so new cases can be added the same way."""

    kind: Literal["last_token", "text_match", "index"]
    text: str | None = None
    occurrence: int | None = None
    index: int | None = None


class Anchor(Strict):
    """A named token position resolved separately in every case."""

    id: Identifier
    rule: AnchorRule


class Site(Strict):
    """One point in the computation. Layers count from zero and passes from one."""

    id: Identifier
    layer_index: int = Field(ge=0)
    pass_number: int = Field(ge=1)
    point: str


class ContrastDirection(Strict):
    """Mean(source) − mean(target) activation over reference cases, measured by the worker."""

    id: Identifier
    kind: Literal["contrast"] = "contrast"
    anchor: Identifier
    case_ids: list[Identifier] = Field(min_length=1)
    site: Identifier | None = Field(
        default=None, description="Measured here, or wherever the edit is applied when omitted."
    )
    normalize: Literal["none", "unit"] = "none"


class VectorDirection(Strict):
    """An explicit vector stored as a numerical asset."""

    id: Identifier
    kind: Literal["vector"] = "vector"
    asset: Digest
    normalize: Literal["none", "unit"] = "none"


Direction = Annotated[ContrastDirection | VectorDirection, Field(discriminator="kind")]


class ActionParameter(Strict):
    """One bounded control: what it edits, where, and how far it may go.

    Every edit starts from the state that arrives at the site, and a value of zero
    leaves that state untouched.
    """

    id: Identifier
    operation: EditOperation
    anchor: Identifier
    sites: list[Identifier] = Field(min_length=1)
    site_mode: Literal["each", "together"] = "each"
    source_site: Identifier | None = None
    source_anchor: Identifier | None = None
    direction: Identifier | None = None
    minimum: float
    maximum: float


class Outcome(Strict):
    """A set of exact continuations whose scores are pooled with log-sum-exp."""

    id: Identifier
    members: list[Annotated[list[TokenId], Field(min_length=1)]] = Field(min_length=1)


class Readout(Strict):
    """Where next-token scores are read and how they are grouped."""

    anchor: Identifier
    score_space: Literal["logit", "log_probability"]
    outcomes: list[Outcome] = Field(default_factory=list)
    top_tokens: int = Field(default=8, ge=0, le=100)


class Observation(Strict):
    """Record how one site moved, optionally projected on a direction."""

    id: Identifier
    anchor: Identifier
    site: Identifier
    direction: Identifier | None = None


class Relation(Strict):
    """A weighted edge saying what score(a) − score(b) should become."""

    a: Identifier
    b: Identifier
    goal: Literal["match_source", "reach", "shift", "hold"]
    amount: float = 0
    weight: float = Field(default=1, ge=0)


class DistanceTerm(Strict):
    """A weighted-graph distance; improving it earns reward."""

    id: Identifier
    weight: float = Field(default=1, ge=0)
    relations: list[Relation] = Field(min_length=1)


class PenaltyTerm(Strict):
    """A nonnegative side effect that costs reward."""

    id: Identifier
    quantity: Quantity
    weight: float = Field(ge=0)


class Objective(Strict):
    """Reward = Σ weight·(distance before − distance after) − Σ weight·penalty."""

    distances: list[DistanceTerm] = Field(default_factory=list)
    penalties: list[PenaltyTerm] = Field(default_factory=list)


class Constraint(Strict):
    """A limit that makes a setting inadmissible without changing its reward."""

    id: Identifier
    quantity: Quantity
    maximum: float


class Controls(Strict):
    """Comparison conditions collected alongside the edits."""

    untouched: bool = True
    self_patch: bool = True
    random_direction_draws: int = Field(default=0, ge=0, le=100)


class Strategy(Strict):
    """How settings were chosen. Changing this leaves the scientific question alone."""

    kind: Literal["grid", "one_at_a_time", "random"]
    values: dict[Identifier, list[float]] = Field(default_factory=dict)
    samples: int = Field(default=0, ge=0)
    seed: Seed = 0


class Numerics(Strict):
    """Agreement required between conditions that ought to be identical."""

    control_tolerance: float = Field(default=1e-6, ge=0)


class Budget(Strict):
    """Hard ceilings a worker must check before it starts."""

    max_trials: int = Field(ge=1, le=1_000_000)
    max_evidence_bytes: int = Field(ge=0)


class ExperimentPlan(Strict):
    """Everything a worker needs besides the cases, the trial list and the assets."""

    episode: Literal["fixed_prefix"] = "fixed_prefix"
    model: ModelRequirement
    anchors: list[Anchor]
    sites: list[Site] = Field(default_factory=list)
    directions: list[Direction] = Field(default_factory=list)
    parameters: list[ActionParameter] = Field(default_factory=list)
    readout: Readout
    observations: list[Observation] = Field(default_factory=list)
    objective: Objective | None = None
    constraints: list[Constraint] = Field(default_factory=list)
    controls: Controls
    strategy: Strategy
    numerics: Numerics = Field(default_factory=Numerics)
    budget: Budget
    retention: Retention = "scores"


# --- trials.jsonl ----------------------------------------------------------------------


class ParameterSetting(Strict):
    """One control's value and the sites it touches in this trial."""

    value: float
    sites: list[Identifier] = Field(min_length=1)


class Trial(Strict):
    """One logical trial. Its key is derived from the experiment digest and this record."""

    index: int = Field(ge=0)
    case: Identifier
    condition: Condition
    settings: dict[Identifier, ParameterSetting] = Field(default_factory=dict)
    draw: int = Field(default=0, ge=0)
    seed: Seed = 0
    pair: str = ""


# --- manifest.json ---------------------------------------------------------------------


class FileEntry(Strict):
    """One file's exact size and contents."""

    path: str
    bytes: int = Field(ge=0)
    sha256: Digest


class AssetEntry(FileEntry):
    """A plain numerical array."""

    dtype: Literal["float32", "float64"]
    shape: list[Annotated[int, Field(ge=1)]] = Field(min_length=1, max_length=4)
    byte_order: Literal["little"] = "little"


class Manifest(Strict):
    """The bundle's table of contents and identity."""

    format: Literal["activation-experiment"] = FORMAT_NAME
    format_version: Literal[1] = FORMAT_VERSION
    experiment_digest: Digest
    question_digest: Digest
    required_operations: list[str]
    files: list[FileEntry]
    assets: list[AssetEntry] = Field(default_factory=list)
    annotations: dict[str, Any] = Field(
        default_factory=dict,
        description="Names for people. Excluded from both digests.",
    )


# --- worker description ----------------------------------------------------------------


class ActivationPoint(Strict):
    """One named place inside a layer."""

    id: str
    label: str
    description: str = ""


class SiteSupport(Strict):
    """Which passes and points of one layer can be read and edited."""

    layer_index: int = Field(ge=0)
    passes: list[Annotated[int, Field(ge=1)]] = Field(min_length=1)
    points: list[str] = Field(min_length=1)
    positions: Literal["any", "last_input_token"] = "any"


class ModelDescriptor(Strict):
    """A worker's account of one installed model."""

    ref: str
    label: str
    description: str = ""
    simulated: bool
    checkpoint_digest: Digest
    tokenizer_digest: Digest
    width: int
    layers: int
    passes: int
    repeated_layers: list[int] = Field(default_factory=list)
    vocabulary_size: int
    vocabulary: Literal["full", "partial"] = "full"
    max_tokens: int
    activation_dtype: str
    score_dtype: str
    points: list[ActivationPoint]
    sites: list[SiteSupport]
    notes: list[str] = Field(default_factory=list)


class WorkerLimits(Strict):
    """Ceilings the worker applies to every request."""

    max_trials_per_execute: int
    max_bundle_bytes: int
    max_sessions: int


class WorkerDescription(Strict):
    """Identity, operations, models and limits of one worker."""

    worker_id: str
    label: str
    protocol_version: Literal[1] = PROTOCOL_VERSION
    simulated: bool
    device: str
    runtime: dict[str, str]
    runtime_digest: Digest
    numerics: dict[str, str]
    isolation: str
    operations: list[str]
    models: list[ModelDescriptor]
    limits: WorkerLimits


# --- receipts --------------------------------------------------------------------------


class AppliedEdit(Strict):
    """What was actually changed at one site.

    An edit whose ``value`` is 0 is skipped, and still listed: it reports no movement and the
    state that arrived as both its before and its after.
    """

    parameter: str
    site: str
    layer_index: int
    pass_number: int
    point: str
    position: int
    token_id: int
    value: float
    displacement_norm: float
    before_sha256: Digest
    after_sha256: Digest


class ScoreSet(Strict):
    """Raw group scores from one forward computation."""

    outcomes: dict[str, float]
    probabilities: dict[str, float]
    outside_probability: float
    distribution_sha256: Digest


class TokenMovement(Strict):
    """One next token before and after the edit."""

    token_id: int
    text: str
    score_before: float
    score_after: float
    probability_before: float
    probability_after: float


class SiteMovement(Strict):
    """How far an observed site moved from its untouched state."""

    norm_before: float
    norm_after: float
    displacement_norm: float
    projection_before: float | None = None
    projection_after: float | None = None


class Measurements(Strict):
    """Raw measured values. Objectives are always recomputable from these alone."""

    score_space: Literal["logit", "log_probability"]
    before: ScoreSet
    after: ScoreSet
    source: ScoreSet | None = None
    quantities: dict[Quantity, float]
    observations: dict[str, SiteMovement] = Field(default_factory=dict)
    top_tokens: list[TokenMovement] = Field(default_factory=list)


class RelationScore(Strict):
    """One comparison edge with its actual and wanted gap."""

    a: str
    b: str
    goal: str
    weight: float
    gap_before: float
    gap_after: float
    gap_target: float


class ScoreComponent(Strict):
    """One inspectable contribution to reward."""

    id: str
    kind: Literal["distance", "penalty"]
    weight: float
    value: float
    contribution: float
    distance_before: float | None = None
    distance_after: float | None = None
    quantity: str | None = None
    relations: list[RelationScore] = Field(default_factory=list)


class ConstraintResult(Strict):
    """One limit and whether the setting stayed inside it."""

    id: str
    quantity: str
    value: float
    maximum: float
    satisfied: bool


class ScoreCard(Strict):
    """Reward with every component that produced it."""

    reward: float | None
    components: list[ScoreComponent]
    constraints: list[ConstraintResult]
    admissible: bool


class EvidenceReference(Strict):
    """A numerical array held by digest and fetched only on request."""

    name: str
    sha256: Digest
    dtype: str
    shape: list[int]
    bytes: int


class Receipt(Strict):
    """The committed outcome of one attempt at one trial."""

    format_version: Literal[1] = FORMAT_VERSION
    identity_version: Literal[1, 2] | None = Field(
        default=None,
        description="Rules the array digests follow. Absent means 1, which hashed -0.0 as it was. "
        "Under 2, every -0.0 becomes +0.0 before an array is hashed or stored.",
    )
    run_id: str
    experiment_digest: Digest
    trial_key: Digest
    measurement_key: Digest
    attempt_id: str
    trial: Trial
    status: Literal["completed", "failed", "unscorable"]
    simulated: bool
    error: str | None = None
    edits: list[AppliedEdit] = Field(default_factory=list)
    measurements: Measurements | None = None
    score: ScoreCard | None = None
    evidence: list[EvidenceReference] = Field(default_factory=list)
    environment: dict[str, str] = Field(default_factory=dict)
    duration_ms: float = 0
    result_sha256: Digest


# --- worker messages -------------------------------------------------------------------


class Message(Strict):
    """Common envelope. ``id`` correlates a reply with its request."""

    protocol_version: Literal[1] = PROTOCOL_VERSION
    id: str = ""


class DescribeRequest(Message):
    """Ask who the worker is and what it can run."""

    type: Literal["describe"] = "describe"


class TokenizeRequest(Message):
    """Turn text into the exact pieces this model sees. No template is applied."""

    type: Literal["tokenize"] = "tokenize"
    model: str
    texts: list[str] = Field(max_length=10_000)


class StageRequest(Message):
    """Transfer one missing payload file, addressed by its digest."""

    type: Literal["stage"] = "stage"
    sha256: Digest
    data_base64: str


class PrepareRequest(Message):
    """Verify a bundle against this worker, reporting any files still missing."""

    type: Literal["prepare"] = "prepare"
    manifest: Manifest


class ExecuteRequest(Message):
    """Run a bounded group of trials."""

    type: Literal["execute"] = "execute"
    run_id: str
    experiment_digest: Digest
    trial_keys: list[Digest] = Field(min_length=1)
    attempt_id: str


class StatusRequest(Message):
    """Reconcile after a disconnect."""

    type: Literal["status"] = "status"
    run_id: str
    after_sequence: int = Field(default=0, ge=0)


class CancelRequest(Message):
    """Stop a run after the trial in progress."""

    type: Literal["cancel"] = "cancel"
    run_id: str


class FetchRequest(Message):
    """Read one evidence array."""

    type: Literal["fetch"] = "fetch"
    sha256: Digest


class OpenSessionRequest(Message):
    """Keep one experiment resident for interactive or learned control."""

    type: Literal["open_session"] = "open_session"
    session_id: str
    experiment_digest: Digest
    mode: Literal["play", "evaluate"] = "play"


class StepRequest(Message):
    """Apply one numbered action to one case, starting from the original state."""

    type: Literal["step"] = "step"
    session_id: str
    update: int = Field(ge=1)
    case: Identifier
    settings: dict[Identifier, ParameterSetting] = Field(default_factory=dict)
    condition: Literal["edit", "random_direction"] = "edit"
    seed: Seed = 0


class CloseSessionRequest(Message):
    """Release a session's resident state."""

    type: Literal["close_session"] = "close_session"
    session_id: str


WorkerRequest = Annotated[
    DescribeRequest
    | TokenizeRequest
    | StageRequest
    | PrepareRequest
    | ExecuteRequest
    | StatusRequest
    | CancelRequest
    | FetchRequest
    | OpenSessionRequest
    | StepRequest
    | CloseSessionRequest,
    Field(discriminator="type"),
]


class TokenPiece(Strict):
    """One token and the characters it covers."""

    id: int
    text: str
    start: int
    end: int


class DescribedReply(Message):
    """Reply to ``describe``."""

    type: Literal["described"] = "described"
    worker: WorkerDescription


class TokenizedReply(Message):
    """Reply to ``tokenize``."""

    type: Literal["tokenized"] = "tokenized"
    pieces: list[list[TokenPiece]]


class StagedReply(Message):
    """Reply to ``stage``."""

    type: Literal["staged"] = "staged"
    sha256: Digest


class PreparedReply(Message):
    """Reply to ``prepare``: either missing digests or a verified plan."""

    type: Literal["prepared"] = "prepared"
    ready: bool
    missing: list[Digest] = Field(default_factory=list)
    experiment_digest: Digest | None = None
    effective: dict[str, str] = Field(default_factory=dict)


class AcceptedReply(Message):
    """First reply to ``execute``."""

    type: Literal["accepted"] = "accepted"
    run_id: str
    trials: int


class TrialStartedReply(Message):
    """Progress event."""

    type: Literal["trial_started"] = "trial_started"
    run_id: str
    sequence: int
    trial_key: Digest


class TrialCommittedReply(Message):
    """One durable result, or an explicit failure, for one trial."""

    type: Literal["trial_committed"] = "trial_committed"
    run_id: str
    sequence: int
    receipt: Receipt


class ExecutedReply(Message):
    """Last reply to ``execute``. Nothing more will be computed for this request.

    ``committed`` can be lower than asked when a cancel took effect, or when the worker needs its
    arrays collected before it can hold more.
    """

    type: Literal["executed"] = "executed"
    run_id: str
    committed: int
    cancelled: bool = Field(
        default=False, description="A cancel has finished taking effect on this request."
    )


class StatusReply(Message):
    """Reply to ``status``, which answers even while a trial is computing."""

    type: Literal["status"] = "status"
    run_id: str
    known: bool
    state: Literal["unknown", "idle", "queued", "running", "cancelling"] = Field(
        default="unknown",
        description="Cancelling lasts from the acknowledgement until the last request has ended.",
    )
    last_sequence: int
    committed: dict[str, str] = Field(description="Trial key to result digest.")
    receipts: list[Receipt] = Field(description="Committed after the acknowledged sequence.")


class CancelledReply(Message):
    """Reply to ``cancel``: the request was heard. It is not proof that anything has stopped."""

    type: Literal["cancelled"] = "cancelled"
    run_id: str
    last_committed: str | None = None
    pending: bool = Field(
        default=False,
        description="Work was queued or running. It has ended once its ``executed`` reply arrives.",
    )


class FetchedReply(Message):
    """Reply to ``fetch``."""

    type: Literal["fetched"] = "fetched"
    sha256: Digest
    dtype: str
    shape: list[int]
    data_base64: str


class SessionReply(Message):
    """Reply to ``open_session`` and ``close_session``."""

    type: Literal["session"] = "session"
    session_id: str
    open: bool


class ObservationReply(Message):
    """Everything a controller may see after one action."""

    type: Literal["observation"] = "observation"
    session_id: str
    update: int
    case: str
    simulated: bool
    edits: list[AppliedEdit]
    measurements: Measurements
    score: ScoreCard
    identity_version: Literal[1, 2] | None = None
    evidence: list[EvidenceReference] | None = Field(
        default=None,
        description="Arrays the digest covers. Absent only in steps recorded before it was added.",
    )
    result_sha256: Digest
    duration_ms: float


class ErrorReply(Message):
    """A refusal. ``code`` is stable; ``message`` is for people."""

    type: Literal["error"] = "error"
    code: str
    message: str
    details: list[str] = Field(default_factory=list)


WorkerReply = Annotated[
    DescribedReply
    | TokenizedReply
    | StagedReply
    | PreparedReply
    | AcceptedReply
    | TrialStartedReply
    | TrialCommittedReply
    | ExecutedReply
    | StatusReply
    | CancelledReply
    | FetchedReply
    | SessionReply
    | ObservationReply
    | ErrorReply,
    Field(discriminator="type"),
]


def plain(model: BaseModel) -> dict[str, Any]:
    """Return JSON data with absent optional fields left out, ready to canonicalize."""

    return model.model_dump(mode="json", exclude_none=True)
