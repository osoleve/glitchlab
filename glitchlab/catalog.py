"""Node catalog exposed to the canvas and enforced by the runner."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

CONTROL_PORT_PREFIX = "control:"
CONTROL_PORT_MODES = {"input", "output", "passthrough"}


def _port(
    name: str,
    value_type: str,
    *,
    required: bool = True,
    multiple: bool = False,
    label: str | None = None,
) -> dict[str, Any]:
    return {
        "name": name,
        "label": label or name.replace("_", " ").title(),
        "type": value_type,
        "required": required,
        "multiple": multiple,
    }


def _field(
    name: str,
    control: str,
    default: Any,
    *,
    label: str | None = None,
    help_text: str = "",
    options: list[dict[str, Any]] | None = None,
    placeholder: str = "",
    value_type: str | None = None,
    inline: bool = False,
    when: dict[str, list[Any]] | None = None,
) -> dict[str, Any]:
    if value_type is None:
        value_type = {
            "checkbox": "boolean",
            "json": "any",
            "number": "number",
            "number_optional": "number",
        }.get(control, "text")
    field = {
        "name": name,
        "label": label or name.replace("_", " ").title(),
        "control": control,
        "type": value_type,
        "default": default,
        "help": help_text,
        "options": options or [],
        "placeholder": placeholder,
        "inline": inline,
    }
    if when is not None:
        field["when"] = when
    return field


def _options(**labels: str) -> list[dict[str, Any]]:
    return [{"label": label, "value": value} for value, label in labels.items()]


def _completion_fields(*, include_boundary_trim: bool = False) -> list[dict[str, Any]]:
    """Controls shared by direct completion and interactive Loom generation."""

    fields = [
        _field("temperature", "number", 0.8, inline=True),
        _field("top_p", "number", 0.95),
        _field("max_tokens", "number", 96, inline=True),
        _field("seed", "number_optional", 151, inline=True),
        _field("stop", "textarea", "", help_text="One stop string per line."),
        _field("logprobs", "number_optional", None),
        _field("extra_body", "json", {}, help_text="Provider-specific request fields."),
        _field(
            "cache_mode",
            "select",
            "use",
            options=[
                {"label": "Use exact-request cache", "value": "use"},
                {"label": "Refresh cached result", "value": "refresh"},
                {"label": "Do not cache", "value": "off"},
            ],
        ),
    ]
    if include_boundary_trim:
        fields.insert(
            5,
            _field(
                "boundary_trim",
                "select",
                "off",
                label="Trim output at",
                help_text=(
                    "Keep content through the last complete sentence or line boundary, "
                    "or discard reasoning through the final </think> tag. Return empty "
                    "text when the selected boundary does not exist."
                ),
                options=[
                    {"label": "Off", "value": "off"},
                    {"label": "Final sentence", "value": "sentence"},
                    {"label": "Final line", "value": "line"},
                    {"label": "After final </think>", "value": "after_think"},
                ],
            ),
        )
    return fields


NODE_DEFINITIONS: list[dict[str, Any]] = [
    {
        "kind": "text_input",
        "label": "Raw text",
        "category": "Text",
        "description": "A literal text value.",
        "inputs": [],
        "outputs": [_port("text", "text")],
        "fields": [
            _field(
                "text",
                "textarea",
                "The future arrives unevenly.",
                inline=True,
            )
        ],
    },
    {
        "kind": "number_input",
        "label": "Number",
        "category": "Values",
        "description": "A numeric value for parameter and control sockets.",
        "inputs": [],
        "outputs": [_port("number", "number")],
        "fields": [_field("value", "number", 0, inline=True)],
    },
    {
        "kind": "template_input",
        "label": "Text with holes",
        "category": "Text",
        "description": "A structured template using ?name holes.",
        "inputs": [],
        "outputs": [_port("template", "template")],
        "fields": [
            _field(
                "template",
                "textarea",
                "?person went to ?store yesterday.",
                help_text="Use ?? for a literal question mark.",
                inline=True,
            )
        ],
    },
    {
        "kind": "fill_hole",
        "label": "Fill hole",
        "category": "Text",
        "description": "Bind one named template hole.",
        "inputs": [
            _port("template", "template"),
            _port("value", "any", required=False),
        ],
        "outputs": [
            _port("template", "template"),
            _port("text", "text", label="Bound text"),
        ],
        "fields": [
            _field("name", "text", "person", placeholder="person", inline=True),
            _field(
                "value",
                "text",
                "Ada",
                help_text="Used when the value port is unconnected.",
                inline=True,
            ),
        ],
    },
    {
        "kind": "render_template",
        "label": "Render template",
        "category": "Text",
        "description": "Resolve a fully bound template to text.",
        "inputs": [_port("template", "template")],
        "outputs": [_port("text", "text")],
        "fields": [],
    },
    {
        "kind": "split",
        "label": "Split",
        "category": "Text",
        "description": "Split text with a literal separator or regular expression.",
        "inputs": [_port("text", "text")],
        "outputs": [_port("items", "collection")],
        "fields": [
            _field("pattern", "text", "\\n", inline=True),
            _field("regex", "checkbox", False, inline=True),
        ],
    },
    {
        "kind": "replace",
        "label": "Replace",
        "category": "Text",
        "description": "Replace literal text or regular-expression matches.",
        "inputs": [_port("text", "text")],
        "outputs": [_port("text", "text")],
        "fields": [
            _field("find", "text", "", inline=True),
            _field("replacement", "text", "", inline=True),
            _field("regex", "checkbox", False, inline=True),
        ],
    },
    {
        "kind": "trim",
        "label": "Trim whitespace",
        "category": "Text",
        "description": "Remove leading and trailing whitespace from text.",
        "inputs": [_port("text", "text")],
        "outputs": [_port("text", "text")],
        "fields": [],
    },
    {
        "kind": "extract_text",
        "label": "Extract delimited text",
        "category": "Text",
        "description": "Take text between optional literal start and end markers.",
        "inputs": [_port("value", "any", label="Text or completion")],
        "outputs": [
            _port("text", "text", label="Extracted text"),
            _port("matched", "boolean"),
        ],
        "fields": [
            _field(
                "start_marker",
                "text",
                "<FILL>",
                help_text="Optional literal marker; empty starts at the beginning.",
                inline=True,
            ),
            _field(
                "end_marker",
                "text",
                "</FILL>",
                help_text="Optional literal marker; empty continues to the end.",
                inline=True,
            ),
            _field(
                "require_match",
                "checkbox",
                True,
                help_text="Fail the node instead of returning an empty unmatched result.",
                inline=True,
            ),
        ],
    },
    {
        "kind": "join",
        "label": "Join",
        "category": "Text",
        "description": "Join a collection with an optional separator.",
        "inputs": [_port("items", "collection")],
        "outputs": [_port("text", "text")],
        "fields": [_field("separator", "text", "\\n", inline=True)],
    },
    {
        "kind": "list_input",
        "label": "List",
        "category": "Flow",
        "description": "A JSON array or one item per line.",
        "inputs": [],
        "outputs": [_port("items", "collection")],
        "fields": [
            _field(
                "items",
                "textarea",
                "first prompt\nsecond prompt",
                inline=True,
            )
        ],
    },
    {
        "kind": "range",
        "label": "Range",
        "category": "Flow",
        "description": "Create a bounded integer collection using Python-style range semantics.",
        "inputs": [],
        "outputs": [_port("items", "collection")],
        "fields": [
            _field("start", "number", 0, inline=True),
            _field("stop", "number", 5, inline=True),
            _field("step", "number", 1, inline=True),
        ],
    },
    {
        "kind": "collect",
        "label": "Collect",
        "category": "Flow",
        "description": "Collect values while preserving each input as one ordered item.",
        "inputs": [_port("item", "any", multiple=True)],
        "outputs": [_port("items", "collection")],
        "fields": [],
    },
    {
        "kind": "flatten",
        "label": "Flatten one level",
        "category": "Flow",
        "description": "Replace nested collection items with their immediate contents.",
        "inputs": [_port("items", "collection")],
        "outputs": [_port("items", "collection")],
        "fields": [],
    },
    {
        "kind": "cartesian",
        "label": "Cartesian product",
        "category": "Flow",
        "description": "Cross two collections into {left, right} records.",
        "inputs": [
            _port("left", "collection"),
            _port("right", "collection"),
        ],
        "outputs": [_port("items", "collection")],
        "fields": [],
    },
    {
        "kind": "select_field",
        "label": "Select field",
        "category": "Flow",
        "description": "Read a dotted field path from a record or collection.",
        "inputs": [_port("value", "any")],
        "outputs": [_port("value", "any")],
        "fields": [_field("path", "text", "text", inline=True)],
    },
    {
        "kind": "passthrough",
        "label": "Passthrough",
        "category": "Flow",
        "description": "Pass one value through unchanged.",
        "inputs": [_port("value", "any")],
        "outputs": [_port("value", "any")],
        "fields": [],
    },
    {
        "kind": "endpoint",
        "label": "Completion endpoint",
        "category": "Models",
        "description": "An OpenAI-compatible endpoint reference.",
        "inputs": [],
        "outputs": [_port("endpoint", "endpoint")],
        "fields": [
            _field(
                "base_url",
                "text",
                "http://127.0.0.1:8000/v1",
                help_text="Base URL ending in /v1; Glitchlab appends /completions.",
                inline=True,
            ),
            _field(
                "api_key_env",
                "text",
                "",
                help_text=(
                    "Environment variable containing the key; never the key itself. "
                    "It is sent only to addresses allowed in GLITCHLAB_KEY_DESTINATIONS."
                ),
            ),
            _field("timeout_seconds", "number", 120),
        ],
    },
    {
        "kind": "openrouter_endpoint",
        "label": "OpenRouter endpoint",
        "category": "Models",
        "description": "OpenRouter's OpenAI-compatible raw completion endpoint.",
        "inputs": [],
        "outputs": [_port("endpoint", "endpoint")],
        "fields": [
            _field(
                "api_key_env",
                "text",
                "OPENROUTER_API_KEY",
                help_text=(
                    "Environment variable containing the key; never the key itself. "
                    "Names other than OPENROUTER_API_KEY need an entry in "
                    "GLITCHLAB_KEY_DESTINATIONS."
                ),
                inline=True,
            ),
            _field(
                "site_url",
                "text",
                "",
                label="Site URL",
                help_text="Optional HTTP-Referer attribution sent to OpenRouter.",
            ),
            _field(
                "app_name",
                "text",
                "Glitchlab",
                help_text="Optional X-OpenRouter-Title attribution sent to OpenRouter.",
            ),
            _field("timeout_seconds", "number", 120),
        ],
    },
    {
        "kind": "model",
        "label": "Model",
        "category": "Models",
        "description": "A completion model identifier.",
        "inputs": [],
        "outputs": [_port("model", "model")],
        "fields": [
            _field(
                "model_id",
                "text",
                "model-id",
                inline=True,
            )
        ],
    },
    {
        "kind": "loom",
        "label": "Loom",
        "category": "Text",
        "description": (
            "Select a text value by branching through model-assisted continuations. "
            "Graph runs emit the selected entry without generating."
        ),
        "inputs": [
            _port("endpoint", "endpoint"),
            _port("model", "model"),
        ],
        "outputs": [_port("text", "text")],
        "fields": _completion_fields(),
        "editor": "loom",
    },
    {
        "kind": "completion",
        "label": "Generate completion",
        "category": "Models",
        "description": "Call /v1/completions without applying a chat template.",
        "inputs": [
            _port("endpoint", "endpoint"),
            _port("model", "model"),
            _port("prompt", "any"),
        ],
        "outputs": [_port("result", "completion")],
        "fields": _completion_fields(include_boundary_trim=True),
    },
    {
        "kind": "glitchling",
        "label": "Glitchling",
        "category": "Glitchlings",
        "description": "Configure one deterministic text corruptor.",
        "inputs": [],
        "outputs": [_port("glitchling", "glitchling")],
        "fields": [
            _field("name", "select", "typogre", options=[], inline=True),
            _field("seed", "number", 151, inline=True),
            _field("params", "json", {}),
        ],
    },
    {
        "kind": "gaggle",
        "label": "Build gaggle",
        "category": "Glitchlings",
        "description": "Build a deterministic composite from connected glitchlings.",
        "inputs": [_port("members", "glitchling", multiple=True)],
        "outputs": [_port("gaggle", "gaggle")],
        "fields": [
            _field("seed", "number", 151, inline=True),
            _field("transcript_target", "text", "last"),
            _field("exclude_patterns", "json", []),
            _field("include_only_patterns", "json", []),
        ],
    },
    {
        "kind": "corrupt",
        "label": "Corrupt",
        "category": "Glitchlings",
        "description": "Apply a glitchling or gaggle while retaining provenance.",
        "inputs": [
            _port("text", "any"),
            _port("corruptor", "any"),
        ],
        "outputs": [_port("result", "corruption")],
        "fields": [],
    },
    {
        "kind": "huggingface_dataset",
        "label": "Hugging Face dataset",
        "category": "Data",
        "description": "Materialize a bounded, ordered slice from a Hub dataset.",
        "inputs": [],
        "outputs": [
            _port("dataset", "dataset"),
            _port("rows", "collection"),
        ],
        "fields": [
            _field("dataset_id", "text", "Salesforce/wikitext", inline=True),
            _field("config_name", "text", "wikitext-2-raw-v1", inline=True),
            _field(
                "revision",
                "text",
                "main",
                help_text="Hub branch, tag, or preferably an immutable commit SHA.",
                inline=True,
            ),
            _field(
                "split",
                "text",
                "train",
                help_text="A split name only; use offset and limit for explicit slicing.",
                inline=True,
            ),
            _field("offset", "number", 0, inline=True),
            _field(
                "limit",
                "number",
                100,
                help_text="Rows to materialize (1-10,000).",
                inline=True,
            ),
            _field(
                "token_env",
                "text",
                "",
                label="Token environment variable",
                help_text=(
                    "Optional environment variable for a private Hub dataset token. "
                    "Names other than HF_TOKEN need an entry in GLITCHLAB_KEY_DESTINATIONS."
                ),
            ),
        ],
    },
    {
        "kind": "read_file",
        "label": "Read file",
        "category": "Files",
        "description": "Read UTF-8 text within the configured workspace.",
        "inputs": [],
        "outputs": [_port("text", "text")],
        "fields": [_field("path", "text", "prompts.txt", inline=True)],
    },
    {
        "kind": "write_file",
        "label": "Write file",
        "category": "Files",
        "description": "Write text, JSON, or JSONL within the configured workspace.",
        "inputs": [_port("value", "any")],
        "outputs": [_port("file", "file")],
        "fields": [
            _field(
                "path",
                "text",
                "runs/output.jsonl",
                help_text=(
                    "Path in the workspace. Inside Glitchlab's own folder, only runs/ "
                    "can be written."
                ),
                inline=True,
            ),
            _field(
                "format",
                "select",
                "jsonl",
                options=[
                    {"label": "JSONL", "value": "jsonl"},
                    {"label": "JSON", "value": "json"},
                    {"label": "Text", "value": "text"},
                ],
                inline=True,
            ),
            _field("overwrite", "checkbox", False),
        ],
    },
    {
        "kind": "preview",
        "label": "Preview",
        "category": "Inspect",
        "description": "Expose a value in the run inspector.",
        "inputs": [_port("value", "any")],
        "outputs": [_port("value", "any")],
        "fields": [],
    },
    {
        "kind": "compare_preview",
        "label": "Compare Preview",
        "category": "Inspect",
        "description": "Align two or more values or sequences for close reading.",
        "inputs": [_port("series", "any", multiple=True)],
        "outputs": [_port("values", "collection")],
        "fields": [],
    },
]


QUANTITY_OPTIONS = _options(
    unrelated_drift="Change in unrelated words (nats)",
    total_drift="Change in the whole prediction (nats)",
    edit_norm="Size of the edit",
    edit_cost="Squared size of the edit",
    outside_probability="Probability outside every word group",
)
NORMALIZE_FIELD = _field(
    "normalize",
    "select",
    "none",
    label="Length",
    options=_options(none="As measured", unit="Scale to length 1"),
)

EXPERIMENT_DEFINITIONS: list[dict[str, Any]] = [
    {
        "kind": "checkpoint",
        "label": "Model under study",
        "category": "Experiment",
        "description": "The exact model and tokenizer an experiment looks inside.",
        "inputs": [],
        "outputs": [_port("checkpoint", "checkpoint", label="Model")],
        "fields": [
            _field(
                "model",
                "select",
                "toy-recurrent-1",
                options=[{"label": "Toy recurrent network", "value": "toy-recurrent-1"}],
                inline=True,
            )
        ],
        "face": "checkpoint",
    },
    {
        "kind": "freeze_cases",
        "label": "Cases",
        "category": "Experiment",
        "description": (
            "The inputs to test. Wire text or a collection into Target, and optionally a "
            "Source to borrow activations from."
        ),
        "inputs": [
            _port("checkpoint", "checkpoint", label="Model"),
            _port("target", "any", label="Target (gets edited)"),
            _port("source", "any", required=False, label="Source (donates)"),
        ],
        "outputs": [_port("cases", "cases")],
        "fields": [
            _field(
                "split",
                "select",
                "search",
                label="Use for",
                help_text=(
                    "Held-out cases stay sealed during runs and play, so they can test a "
                    "setting that was chosen without them."
                ),
                options=_options(search="Searching", held_out="Held-out test"),
                inline=True,
            ),
            _field(
                "family",
                "text",
                "",
                help_text="A name for cases that belong together, such as one sentence frame.",
            ),
        ],
        "face": "cases",
    },
    {
        "kind": "activation_site",
        "label": "Activation site",
        "category": "Experiment",
        "description": "Pick a token, and the layers and passes to reach inside the model.",
        "inputs": [_port("cases", "cases")],
        "outputs": [_port("site", "site")],
        "fields": [
            _field(
                "token",
                "select",
                "match",
                options=_options(
                    match="Find a word", last="Last token", index="Count from the start"
                ),
            ),
            _field(
                "match",
                "text",
                "",
                label="Word",
                help_text="Found separately in the target and the source.",
                placeholder="bass",
                when={"token": ["match"]},
            ),
            _field(
                "occurrence",
                "select",
                "last",
                label="Which one",
                options=_options(
                    last="Last", first="First", second="Second", third="Third", fourth="Fourth"
                ),
                when={"token": ["match"]},
            ),
            _field(
                "index",
                "number",
                0,
                label="Token number",
                help_text="Starts at 0. Negative numbers count from the end.",
                when={"token": ["index"]},
            ),
            _field(
                "visits",
                "text",
                "L2P2",
                label="Layers and passes",
                value_type="any",
                help_text=(
                    "L2P2 is layer 2, pass 2. Ranges such as L2-4P1-3 work, and so does all."
                ),
            ),
            _field(
                "point",
                "select",
                "residual_after_layer",
                label="Point in the layer",
                options=[{"label": "After the layer", "value": "residual_after_layer"}],
            ),
        ],
        "face": "site",
    },
    {
        "kind": "edit_activation",
        "label": "Edit activation",
        "category": "Experiment",
        "description": "Change the activation at a site by a bounded strength.",
        "inputs": [
            _port("site", "site", label="Site to edit"),
            _port("source_site", "site", required=False, label="Borrow from another site"),
            _port("direction", "direction", required=False),
        ],
        "outputs": [_port("edit", "edit")],
        "fields": [
            _field(
                "operation",
                "select",
                "interpolate",
                label="Edit",
                options=_options(
                    interpolate="Move toward the source",
                    add_direction="Add a direction",
                    attenuate="Turn it down",
                ),
                inline=True,
            ),
            _field(
                "values",
                "text",
                "0, 0.5, 1",
                label="Strengths to test",
                value_type="any",
                help_text="Numbers, or a range such as 0:1:0.25. 0 leaves the state alone.",
                inline=True,
            ),
            _field("minimum", "number", 0, label="Lowest allowed"),
            _field("maximum", "number", 1, label="Highest allowed"),
            _field(
                "site_mode",
                "select",
                "each",
                label="Several sites",
                options=_options(each="Test each one alone", together="Edit all at once"),
            ),
        ],
        "face": "edit",
    },
    {
        "kind": "contrast_direction",
        "label": "Contrast direction",
        "category": "Experiment",
        "description": (
            "The average difference between each example's source and target, measured by the "
            "worker when the experiment runs."
        ),
        "inputs": [
            _port("examples", "cases", label="Example pairs"),
            _port("site", "site", label="Token to compare"),
        ],
        "outputs": [_port("direction", "direction")],
        "fields": [
            _field(
                "measure_at",
                "select",
                "edit",
                label="Measured at",
                options=_options(
                    edit="Wherever it is used", wired="The layer and pass wired in"
                ),
            ),
            deepcopy(NORMALIZE_FIELD),
        ],
    },
    {
        "kind": "direction_vector",
        "label": "Direction from numbers",
        "category": "Experiment",
        "description": "A direction you already have, one number per activation dimension.",
        "inputs": [_port("checkpoint", "checkpoint", label="Model")],
        "outputs": [_port("direction", "direction")],
        "fields": [
            _field(
                "vector",
                "textarea",
                "",
                label="Numbers",
                value_type="any",
                placeholder="0.1, -0.2, …",
            ),
            deepcopy(NORMALIZE_FIELD),
        ],
    },
    {
        "kind": "outcome_group",
        "label": "Word group",
        "category": "Experiment",
        "description": "Next words that count as the same answer. Their probabilities add up.",
        "inputs": [_port("checkpoint", "checkpoint", label="Model")],
        "outputs": [_port("outcome", "outcome", label="Words")],
        "fields": [
            _field(
                "words",
                "textarea",
                "guitar\ndrums",
                label="Words",
                value_type="any",
                help_text="One per line. Spaces inside a line count.",
            ),
            _field(
                "leading_space",
                "checkbox",
                True,
                label="Add a space before each word",
                help_text="Most models treat “ guitar” and “guitar” as different tokens.",
            ),
        ],
        "face": "words",
    },
    {
        "kind": "observe_activation",
        "label": "Watch activation",
        "category": "Experiment",
        "description": "Record how far a site moves, without editing it.",
        "inputs": [
            _port("site", "site"),
            _port("direction", "direction", required=False, label="Measure along"),
        ],
        "outputs": [_port("measurement", "measurement")],
        "fields": [],
    },
    {
        "kind": "compare_outcomes",
        "label": "Compare word groups",
        "category": "Experiment",
        "description": "Say what the gap score(A) − score(B) should become.",
        "inputs": [_port("a", "outcome", label="A"), _port("b", "outcome", label="B")],
        "outputs": [_port("criterion", "criterion", label="Goal")],
        "fields": [
            _field(
                "goal",
                "select",
                "match_source",
                options=_options(
                    match_source="Match the source's gap",
                    reach="Reach a set gap",
                    shift="Shift the gap by",
                    hold="Keep the gap where it is",
                ),
                inline=True,
            ),
            _field(
                "amount",
                "number",
                2,
                label="Gap",
                help_text="In the model's score units. Positive favors A.",
                inline=True,
                when={"goal": ["reach", "shift"]},
            ),
            _field(
                "weight",
                "number",
                1,
                label="Importance",
                help_text="How much this goal counts against the others.",
            ),
        ],
        "face": "comparison",
    },
    {
        "kind": "penalty",
        "label": "Side-effect price",
        "category": "Experiment",
        "description": "Take reward away for an unwanted side effect.",
        "inputs": [],
        "outputs": [_port("criterion", "criterion", label="Price")],
        "fields": [
            _field(
                "quantity",
                "select",
                "unrelated_drift",
                label="Side effect",
                options=QUANTITY_OPTIONS,
                inline=True,
            ),
            _field("weight", "number", 0.1, label="Price per unit", inline=True),
        ],
    },
    {
        "kind": "constraint",
        "label": "Limit",
        "category": "Experiment",
        "description": "Rule out settings that go too far, without changing their reward.",
        "inputs": [],
        "outputs": [_port("constraint", "constraint", label="Limit")],
        "fields": [
            _field(
                "quantity",
                "select",
                "edit_norm",
                label="Limit on",
                options=QUANTITY_OPTIONS,
                inline=True,
            ),
            _field("maximum", "number", 2, inline=True),
        ],
    },
    {
        "kind": "objective",
        "label": "Objective",
        "category": "Experiment",
        "description": (
            "Combine goals and prices into one reward. Objectives can feed other objectives."
        ),
        "inputs": [
            _port("criteria", "criterion", required=False, multiple=True, label="Goals and prices"),
            _port("parts", "objective", required=False, multiple=True, label="Other objectives"),
        ],
        "outputs": [_port("objective", "objective")],
        "fields": [
            _field(
                "weight",
                "number",
                1,
                label="Importance",
                help_text="Multiplies everything wired in here.",
            )
        ],
        "face": "objective",
    },
    {
        "kind": "experiment",
        "label": "Experiment",
        "category": "Experiment",
        "description": "Check, run, play with or export everything wired in.",
        "inputs": [
            _port("cases", "cases", multiple=True),
            _port("edits", "edit", required=False, multiple=True),
            _port("outcomes", "outcome", required=False, multiple=True, label="Word groups"),
            _port("objective", "objective", required=False),
            _port("limits", "constraint", required=False, multiple=True),
            _port("measurements", "measurement", required=False, multiple=True, label="Also watch"),
        ],
        "outputs": [_port("experiment", "experiment")],
        "fields": [
            _field(
                "question",
                "textarea",
                "",
                help_text="What you want to find out, kept with every result.",
                placeholder="Does this layer decide which meaning wins?",
            ),
            _field(
                "strategy",
                "select",
                "grid",
                label="Settings to try",
                help_text="Changing this keeps the same question.",
                options=_options(
                    grid="Every combination",
                    one_at_a_time="One edit at a time",
                    random="Random settings",
                ),
            ),
            _field(
                "samples",
                "number",
                20,
                label="Random settings",
                when={"strategy": ["random"]},
            ),
            _field(
                "self_patch",
                "checkbox",
                True,
                label="Check that patching alone changes nothing",
                help_text="Writes each state back onto itself. Any change means a broken setup.",
            ),
            _field(
                "random_draws",
                "number",
                0,
                label="Random pushes to compare with",
                help_text="Extra trials that show what an arbitrary push does at each setting.",
            ),
            _field(
                "read_at",
                "select",
                "last_token",
                label="Read scores",
                options=_options(last_token="After the last token", edited_token="At the edit"),
            ),
            _field("seed", "number", 151),
            _field(
                "retention",
                "select",
                "scores",
                label="Keep",
                options=_options(
                    scores="Scores only",
                    vectors="Scores and edited states",
                    distributions="Everything, with full predictions",
                ),
            ),
            _field("max_trials", "number", 500, label="Most trials"),
            _field("max_evidence_mb", "number", 256, label="Most evidence (MB)"),
        ],
        "face": "experiment",
    },
]
NODE_DEFINITIONS.extend(EXPERIMENT_DEFINITIONS)


def get_catalog(
    glitchling_options: list[dict[str, Any]] | None = None,
    experiment_options: dict[tuple[str, str], list[dict[str, Any]]] | None = None,
) -> list[dict[str, Any]]:
    """Return an isolated catalog copy with live Glitchlings and experiment choices.

    ``experiment_options`` maps a node kind and field name to what workers offer now.
    """

    catalog = deepcopy(NODE_DEFINITIONS)
    options = glitchling_options or [{"label": "Typogre", "value": "typogre"}]
    for definition in catalog:
        for field in definition["fields"]:
            live = (experiment_options or {}).get((definition["kind"], field["name"]))
            if live:
                field["options"] = live
        if definition["kind"] != "glitchling":
            continue
        for field in definition["fields"]:
            if field["name"] == "name":
                field["options"] = options
                break
    return catalog


def definitions_by_kind() -> dict[str, dict[str, Any]]:
    """Return canonical node definitions indexed by kind."""

    return {definition["kind"]: definition for definition in NODE_DEFINITIONS}


def control_port_name(field_name: str) -> str:
    """Return the stable graph-port name for a promoted node control."""

    return f"{CONTROL_PORT_PREFIX}{field_name}"


def with_control_ports(
    definition: dict[str, Any],
    control_ports: dict[str, str] | None,
) -> dict[str, Any]:
    """Return a node definition extended with its promoted control ports."""

    expanded = deepcopy(definition)
    expanded["inputs"] = [
        port for port in expanded["inputs"] if "control" not in port
    ]
    expanded["outputs"] = [
        port for port in expanded["outputs"] if "control" not in port
    ]
    fields = {field["name"]: field for field in expanded["fields"]}
    for field_name, mode in (control_ports or {}).items():
        field = fields.get(field_name)
        if field is None:
            raise ValueError(
                f"{definition['label']} has no configurable control {field_name!r}."
            )
        if mode not in CONTROL_PORT_MODES:
            raise ValueError(
                f"Control {field_name!r} has invalid port mode {mode!r}."
            )
        port = _port(
            control_port_name(field_name),
            field["type"],
            required=False,
            label=field["label"],
        )
        port["control"] = field_name
        if mode in {"input", "passthrough"}:
            expanded["inputs"].append(deepcopy(port))
        if mode in {"output", "passthrough"}:
            expanded["outputs"].append(deepcopy(port))
    return expanded
