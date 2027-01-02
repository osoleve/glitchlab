# Experiment payload, version 1

An experiment payload is a small folder, usually zipped, that says exactly what to run. It holds
no code and refers to nothing outside itself except a model checkpoint, which it names by digest.

Anyone should be able to write a reader from this page alone. The machine-readable contract is
[`payload.schema.json`](payload.schema.json), generated from `glitchlab/experiments/schema.py`.

## Files

| File | Contents |
| --- | --- |
| `manifest.json` | Format version, digests, file list, required operations, names for people |
| `plan.json` | Sites, edits, readout, objective, limits, controls, budget |
| `cases.jsonl` | One case per line: exact token IDs and where each anchor lands |
| `trials.jsonl` | One trial per line, in the order they should run |
| `assets/<sha256>` | Plain little-endian arrays, such as a steering direction |

No other path is allowed. A reader refuses a zip with an unexpected name, a repeated name, a
symlink, or an unpacked size over its limit, before it parses anything.

## Canonical JSON

Every JSON file, and every line of a `.jsonl` file, is in
[RFC 8785](https://www.rfc-editor.org/rfc/rfc8785) form:

- UTF-8, no whitespace, keys sorted by UTF-16 code units.
- Numbers use the ECMAScript layout: `1`, not `1.0`, and `1e+21`, not `1e21`.
- No NaN or infinity, no repeated keys, no integer beyond 2⁵³ − 1.
- `null` never appears. An optional field with no value is left out, and so is a null entry in a
  case's free-form `metadata`.
- Fields with defaults are written out, so a reader never has to know a default.

Each `.jsonl` line ends with `\n`, including the last. A file that parses but is not in this form is
refused, so equal meaning always gives equal bytes.

## Identity

All digests are lowercase hexadecimal SHA-256.

| Digest | Covers | Changes when |
| --- | --- | --- |
| **Experiment** | `format`, `format_version`, `required_operations`, `files`, `assets` | Anything that is run changes |
| **Question** | `plan` without `strategy`, `controls`, `budget` and `retention`, and all `cases` | What is being asked changes |
| **Trial key** | `{"experiment": <experiment digest>, "trial": <trial object>}` | That trial changes |
| **Token digest** | Token IDs as little-endian uint32, back to back | The input changes |

Each of the first three is the SHA-256 of the canonical JSON of an object with exactly the listed
keys. `files` and `assets` are the manifest's own arrays: `files` lists `plan.json`, `cases.jsonl`,
and `trials.jsonl`, `assets` lists the assets, and `manifest.json` is in neither. The question digest
covers
`{"cases": [...], "plan": {...}}`.

`manifest.annotations` holds titles, labels, display order, and the text of each outcome's tokens. It is outside every digest, so
renaming a node or moving it on the canvas cannot change what an experiment is.

A sweep, a person, and an optimizer working on the same question share its question digest. That is
how Glitchlab counts how often a held-out set has been opened.

## The plan

### Model

`model` names the checkpoint and tokenizer by digest. A worker must refuse a plan whose digests,
width, or vocabulary size differ from what it has loaded. `vocabulary` is always `full`: scores for
part of the vocabulary cannot establish a probability. `prompt_template` is always `none`: the
worker feeds the listed token IDs and nothing else. `episode` is always `fixed_prefix`: one forward
computation over that input, with no generated tokens carried from one trial to the next.

### Anchors and sites

An **anchor** is a named token position. `rule` records how it was chosen, for people. The position
that counts is in each case, under `anchors[<id>].target` and, when there is a source,
`anchors[<id>].source`, each with an `index` and the `token_id` expected there.

A **site** is one point in the computation:

- `layer_index` counts from 0.
- `pass_number` counts from 1. A layer that is not repeated has only pass 1.
- `point` is a name from the worker's own description, such as `residual_after_layer`.

### Edits

Each entry in `parameters` is one bounded control. Write *h* for the state that arrives at the site,
*s* for the strength, and *x* for a donor or direction. Zero always means "leave it alone".

| `operation` | New state |
| --- | --- |
| `interpolate` | *h* + *s*·(*x* − *h*), and exactly *x* when *s* = 1 |
| `add_direction` | *h* + *s*·*x* |
| `attenuate` | *h* − *s*·*h* |

- *h* already includes the effect of any earlier edit in the same forward pass.
- Several edits at one place are each worked out from the same arriving *h*, and their changes are
  added in plan order. An edit with *s* = 0 is dropped first, so it cannot disturb an exact copy beside
  it, and is [still recorded](receipts.md#applying-an-edit).
- The result must not depend on how the formula is written. Only the sign of zero can, and digests
  [ignore it](receipts.md#arrays).
- For `interpolate`, *x* is the untouched **source** input's state at `source_site` and
  `source_anchor`, or at the edit's own site and anchor when those are absent.
- `minimum` and `maximum` are hard limits. A worker refuses a value outside them.
- `site_mode` is `each` (a trial uses exactly one of `sites`) or `together` (it uses all of them).
- An edit lasts for one forward computation. Every trial starts from the untouched input.

A **direction** is either `vector`, an asset with exactly `width` numbers, or `contrast`: the mean
over `case_ids` of (source state − target state), measured by the worker at the direction's `anchor`
and at its `site`, or wherever the edit is applied when `site` is absent. `normalize: "unit"` scales
it to length 1, and a direction of length zero is an error. Contrast cases have the split `reference` and are never scored.

### Readout

Scores are read at the target position of `readout.anchor`. They are the model's scores for the
*next* token, before any sampling.

An **outcome** is a set of exact continuations, each a list of token IDs. No member may be a prefix
of another, in any outcome, so their probabilities can be added.

| `score_space` | An outcome's score |
| --- | --- |
| `logit` | log Σ exp(logit of each member). All members are single tokens. |
| `log_probability` | log Σ P(member), where P is the whole continuation's probability |

For a continuation longer than one token, the model reads the input up to and including the readout
position, then the member's own earlier tokens. Input tokens after the readout position are dropped
for that run. The same edits stay in force, except any placed after the readout position.

### Quantities

| Name | Meaning |
| --- | --- |
| `edit_cost` | Sum over edited places of ‖after − before‖² |
| `edit_norm` | √`edit_cost` |
| `total_drift` | KL(untouched ‖ edited) of the next-token distribution at the readout position, in nats |
| `unrelated_drift` | The same, over every token that is not the first token of any member, renormalized |
| `outside_probability` | 1 − Σ P(outcome) after the edit |

A place is one site at one token position. *Before* is the state arriving there in the edited run, and
several edits at one place count once, by their total. Edits after the readout position count too. The
extra runs for longer continuations do not.

### Observations

Each entry in `observations` watches one site without changing it. It compares the state there in the
untouched run with the state in the edited run, and reports both lengths and the length of
their difference. With a direction *d*, it also reports *state·d ÷ ‖d‖* for each. A contrast
direction that has no `site` is measured at the observed site.

### Objective

For a comparison between outcomes *a* and *b*, the gap is score(*a*) − score(*b*). Its target is:

| `goal` | Target gap |
| --- | --- |
| `match_source` | The gap on the untouched source input |
| `reach` | `amount` |
| `shift` | The untouched target's gap + `amount` |
| `hold` | The untouched target's gap |

A distance term measures how far its comparisons are from their targets:

    distance = √ Σ weight · (gap − target)²

    reward = Σ weight·(distance before − distance after) − Σ weight·penalty

In a receipt, a distance component's `value` is before − after, and it contributes weight·value. A
penalty is the quantity measured after the edit, not its change, and it contributes −weight·value.

Zero distance means every listed comparison holds. It does not mean two predictions are the same:
outcomes that no comparison connects can drift freely. That makes it a pseudometric. Adding the same
amount to every score changes nothing.

`constraints` never affect reward. One is satisfied when its quantity is at most `maximum`. A setting
is admissible when all of them are satisfied.

### Trials

| `condition` | What happens |
| --- | --- |
| `untouched` | No edit. `settings` is empty. |
| `self_patch` | Each site's own untouched state is written back. The value is recorded but unused. |
| `edit` | The settings are applied. |
| `random_direction` | Each place moves as far as the real edit moved it, in a seeded direction. |

`settings` maps every control to a `value` and its `sites`. `pair` groups trials to compare with each
other: an edit and the random edits matched to it share one, and matching trials also have equal
`settings`. `draw` numbers the random edits within a
pair. Trials use search cases only. Held-out cases are in `cases.jsonl` so their contents are fixed
in advance, but no trial may name one.

### Random numbers

Every draw is a hash, so any language gives the same one:

    word(seed, label, index) = first 8 bytes of SHA-256("<seed>:<label>:<index>"), big-endian
    sign = +1 if word ≥ 2⁶³, else −1

A random edit at a place uses the trial's `seed`, the label
`"<layer_index>/<pass_number>/<point>/<position>"`, and index 0 … width − 1. Each number is
± (norm ÷ √width), where norm is how far the real edit moved that place. All places are measured with
the real edit first, then the random edits are applied together. `<position>` is the index in the
target input, and each random vector is added to the state that arrives during the random run.

### What to keep

| Field | Meaning |
| --- | --- |
| `readout.top_tokens` | How many tokens to report with their scores before and after, chosen by the larger of the two probabilities |
| `retention` | `scores`: no arrays. `vectors`: also each edited place's state before and after. `distributions`: also the full score vectors |
| `numerics.control_tolerance` | The largest difference allowed between conditions that should be identical, such as `untouched` and `self_patch` |
| `budget` | The most trials and evidence bytes this experiment may use. A worker stops rather than exceed it. [What counts](receipts.md#how-much-is-kept) |

## Compatibility

- A reader refuses a `format_version` it does not know, and any field it does not know.
- `required_operations` lists each operation with its own version, such as `edit.interpolate/1`. A
  worker refuses a plan that needs one it lacks.
- A new operation, goal, or quantity gets a new name or number. The meaning of an existing one never
  changes.

These operations exist in version 1. A plan lists the ones it uses.

| Operation | Needed when |
| --- | --- |
| `episode.fixed_prefix/1`, `measure.drift/1` | Always |
| `readout.logit/1`, `readout.log_probability/1` | By `readout.score_space` |
| `readout.continuation/1` | Any member is longer than one token |
| `edit.interpolate/1`, `edit.add_direction/1`, `edit.attenuate/1` | A control uses that operation |
| `direction.vector/1`, `direction.contrast/1` | A direction of that kind is listed |
| `observe.site/1` | `observations` is not empty |
| `objective.graph_distance/1` | There is an objective |
| `control.self_patch/1`, `control.random_direction/1` | That control is switched on |
