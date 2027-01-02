# Receipts and digests

How to turn one finished trial into a receipt that someone else can reproduce, byte for byte. This page
is enough to write one without reading Glitchlab's source. Fixed examples of everything here are in
[`golden.json`](golden.json), and the fields are in [`worker.schema.json`](worker.schema.json).

Every digest is a lowercase hexadecimal SHA-256. "The digest of" a JSON value means the SHA-256 of its
[canonical JSON](payload.md#canonical-json), as UTF-8 with no newline at the end.

## Left out or empty

Canonical JSON never contains `null`. What remains is decided field by field:

| Kind of field | No value |
| --- | --- |
| Optional, such as `reward` or `error` | Left out |
| List or map, such as `evidence` or `observations` | Written as `[]` or `{}` |
| Anything with a default, such as `admissible` | Written with its value |

`0` and "left out" are different. A reward of 0 is `"reward":0`. An experiment with no objective has no
`reward` at all. Integers and whole floats look the same: `1`.

## Arrays

States and score vectors become bytes in one way, whatever the model computes in:

1. Widen each number to IEEE 754 binary64. Widening from BF16, FP16 or FP32 is exact.
2. Replace −0 with +0. In most languages, adding `0.0` does it.
3. Write the numbers in index order, 8 bytes each, little-endian. No header, no padding.

The digest covers those bytes. A state of width 16 is 128 bytes, and a score vector over 381 tokens is
3,048.

Step 2 is there because two correct formulas can disagree about the sign of zero. For a state of −2,
turning it off completely gives +0 as *h* + (−1·*h*) and −0 as (1 − 1)·*h*. Both mean zero, so both
must have one digest.

### Older receipts

`identity_version` says which rules a receipt's array digests follow.

| `identity_version` | Rule |
| --- | --- |
| Left out | 1. Step 2 did not exist, and −0 was hashed as it was. |
| `2` | The three steps above |

Write `2` in anything new. A receipt is always checked under its own rules, so old ones stay valid and
are never rewritten. Only a receipt with a −0 in an array has different digests under the two.

## Applying an edit

Write *h* for the state that arrives at a place. For one place, with every edit that names it:

1. Drop every edit whose strength is 0. They do not reach the model.
2. If what remains is one full `interpolate` (strength 1), the new state is a copy of the source. Nothing is
   added or multiplied, so the copy is exact.
3. Otherwise work out each edit's change from the same *h*, add the changes to *h* in plan order, and
   use the sum.

| `operation` | Its change |
| --- | --- |
| `interpolate` | *s*·(*x* − *h*) |
| `add_direction` | *s*·*x* |
| `attenuate` | (−*s*)·*h* |

Step 1 comes first on purpose. A full interpolation beside a zero edit is still an exact copy.

A dropped edit is still listed in `edits`, so the request stays visible: `value` is 0,
`displacement_norm` is 0, and both digests are of the state that arrived. Its arrays are kept too, if
the plan keeps arrays. In a `self_patch` trial nothing is dropped, because writing the state back is the
test.

Several edits can share a place. Each then reports the same before and after, which are the place's, not
its own share.

## Measurements

| Field | What it is |
| --- | --- |
| `before`, `after` | Group scores from the untouched run and the edited run |
| `source` | The same for the untouched source input. Left out when the case has no source. |
| `quantities` | See [Quantities](payload.md#quantities) |
| `observations` | One entry for each watched site |
| `top_tokens` | The likeliest next tokens, with their scores before and after |

Inside `before`, `after` and `source`:

- `outcomes` are scores in the plan's `score_space`. For `logit` that is the log-sum-exp of **raw
  logits**, as they come out of the model, before any softmax.
- `probabilities` are shares of the whole softmax, over every token in the vocabulary. They are not
  renormalized over the groups.
- `distribution_sha256` is the array digest of the full **raw logit vector** at the readout position, in
  token-ID order. It is not a digest of probabilities, even when `score_space` is `log_probability`.

## Evidence

`evidence` lists the arrays kept for a trial, each with its `name`, `sha256`, `dtype` (always `float64`),
`shape` (one number, the length) and `bytes` (8 × length). The order is part of the result digest:

1. For each edit, in plan order, and for each of its sites in the trial's order:
   `edit/<parameter>/<site>/before`, then `edit/<parameter>/<site>/after`.
2. For each observation, in plan order: `observe/<observation>/before`, then
   `observe/<observation>/after`.
3. `scores/before`, then `scores/after`.

`retention` decides how much of that list exists: nothing for `scores`, 1 and 2 for `vectors`, all of it
for `distributions`. An `untouched` trial has no edits, so it has no `edit/` arrays. Equal arrays share a
digest and may be stored once, but each is listed.

## Digests in a receipt

| Field | The digest of |
| --- | --- |
| `trial_key` | `{"experiment": <experiment digest>, "trial": <the trial object>}` |
| `measurement_key` | See below |
| `result_sha256` | `{"edits": [...], "evidence": [...], "measurements": {...}, "score": {...}}`, each exactly as in the receipt |
| `result_sha256` of a trial that produced nothing | `{"error": <text>, "status": "failed"}`, or `"unscorable"` |

`result_sha256` covers no time, machine, run, or attempt, so the same numbers always get the same
digest. It does cover the score, so a changed reward is visible.

`measurement_key` says what was measured, apart from how it is scored. Experiments that differ only in
their objective or in how much they keep share it. It is the digest of an object with four keys:

| Key | Value |
| --- | --- |
| `plan` | `plan.json` without `objective`, `constraints`, `strategy`, `controls`, `budget`, `retention` and `numerics` |
| `case` | The whole case |
| `references` | Every case with the split `reference`, in file order. `[]` if there are none. |
| `trial` | The trial without `index` and `pair` |

`golden.json` has the full text that was hashed for one `measurement_key` and one `result_sha256`, from
trial 16 of the [bank experiment](bank/README.md).

## How much is kept

`budget.max_evidence_bytes` counts the bytes in every receipt's `evidence`, added up over every trial,
controls included. An array listed twice counts twice, even if it is stored once. That makes the total a
property of the plan, so Glitchlab can work it out before anything runs. The editor's **Most evidence
(MB)** uses 1 MB = 1,048,576 bytes.

| When | What happens |
| --- | --- |
| Compiling | A plan that needs more than its limit is refused, with the size it needs |
| Starting a run | Glitchlab checks the same sum again, for payloads that came from elsewhere |
| `execute` | Before each trial, the worker refuses with `evidence_limit` if the trial would pass the limit |
| Committing | Glitchlab counts again, under a lock, so retries and parallel work cannot slip past |

Exactly at the limit is allowed. Stopping there leaves the run `over_evidence_limit`. Every receipt and
array already committed stays, and nothing is dropped to make room.

A worker's own memory is separate. If it cannot hold more arrays until some are fetched, it ends `execute`
early with what it has, or answers `evidence_full` if it could do nothing. Glitchlab fetches and asks again.

If a worker dies between sending a receipt and handing over its arrays, the receipt is kept and the run says how
many arrays never arrived. Scores do not depend on them. Run the experiment again to get them.

## Checking the reward

Glitchlab works out every reward again from `measurements`, for batches, live steps, searches, held-out
tests, resumed runs and imported files. Each result gets a verdict:

| Verdict | Means | Used for ranking, plots and searches |
| --- | --- | --- |
| `verified` | The numbers support the claim | Yes, with the recalculated reward |
| `disputed` | They contradict it, or contradict each other | No |
| `unverified` | There is not enough to tell | No |

| Compared | Tolerance, relative or absolute |
| --- | --- |
| Rewards and their parts | 10⁻⁹ |
| Norms, drifts, and scores worked out again from kept arrays | 10⁻⁶ |
| Two results for one trial | The plan's `control_tolerance` |

The claim, the recalculated value and the reasons are all kept and shown. A disputed reward is never
replaced without saying so. If the measurements themselves hold up, they can still be read, because only the
reward is in doubt. Everything that raised a doubt travels with an exported run, in `conflicts.jsonl` and
`doubts.jsonl`, and the verdict is worked out again on import.

## Exact or close

Two questions are easy to mix up:

- **Is this the same artifact?** Digests answer that. One different bit gives a different digest.
- **Are these the same result?** Tolerances answer that. Another device, precision, batch size or prefill
  path can change low bits without changing what happened.

A different digest alone is not a dispute. Glitchlab compares the numbers and reports the largest
difference. So a worker should never round to make digests match.

## Naming a checkpoint and a tokenizer

`checkpoint_digest` and `tokenizer_digest` name files by their contents. One recipe covers a single
file, many shards, and a tokenizer folder:

1. List every file that affects the numbers: all weight shards, their index, and the config. For the
   tokenizer, list its own files, including any merges, special tokens, and added-token files.
2. For each, write `{"bytes": <size>, "path": <path>, "sha256": <digest of the contents>}`. Paths are
   relative to the model's folder, with forward slashes. Follow links, so a cache full of links and a
   plain copy agree.
3. Sort by the UTF-8 bytes of `path`.
4. Take the digest of that list.

```bash
uv run glitchlab-experiment digest path/to/model "*.safetensors" "*.json"
```

A weight converted to another precision is another file, so it has another digest. That is right: it
gives other numbers. The toy model is one JSON file and uses a simpler rule, described [on its
page](toy-model.md#digests).