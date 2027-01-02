# Worker contract, protocol version 1

A worker owns a model and runs trials. Glitchlab sends it an [experiment payload](payload.md) and
gets back receipts. This page is for someone writing a worker on other hardware.

## The short way

Most of a worker is the same for any model, and it is already written. Subclass
`ActivationEngine` in `glitchlab/experiments/activation_engine.py`:

```python
class MyEngine(ActivationEngine):
    def models(self): ...
    def tokenize(self, model, text): ...
    def token_text(self, model, token_id): ...
    def run(self, model, tokens, *, readouts, captures=(), edits=None): ...
```

`run` restores the untouched input, applies the edits, and returns full next-token scores at
`readouts` and states at `captures`, plus the state before and after each edit. Then serve it:

```python
serve_lines(WorkerService(MyEngine()), sys.stdin, sys.stdout)
```

`WorkerService` handles validation, retries, receipts, cancellation, live sessions, and every
operation in the payload, including objectives and controls. `toy_engine.py` is a complete example
in about 100 lines.

## Transport

One JSON object per line, in both directions, over the worker's standard input and output. Anything
that can carry two byte streams will do. Glitchlab starts the command itself:

```
GLITCHLAB_EXPERIMENT_WORKERS=lab=ssh lab-machine glitchlab-worker
```

Separate several workers with semicolons. Only the operator sets this. A graph or payload cannot add
a worker, name a path, or supply a command.

Send logs to standard error. Standard output carries protocol lines only.

Every message has `protocol_version: 1`, a `type`, and an `id`. A reply repeats its request's `id`.
The exact fields are in [`worker.schema.json`](worker.schema.json).

Requests may overlap. A worker must keep reading while it computes, and answer `status` and `cancel`
from the reading loop even when a trial takes minutes. Work waits in order, one queue for `execute` and
one for `step`.

## Messages

| Request | Reply | Purpose |
| --- | --- | --- |
| `describe` | `described` | Models, sites, precision, device, operations, limits |
| `tokenize` | `tokenized` | Text to exact tokens, with no template |
| `prepare` | `prepared` | Offer a manifest. Lists files the worker lacks, or confirms it is ready. |
| `stage` | `staged` | Send one missing file, by digest |
| `execute` | `accepted`, then `trial_started` and `trial_committed` for each trial, then `executed` | Run some trials |
| `status` | `status` | What was committed, and whether the run is queued, running, or stopping |
| `cancel` | `cancelled` | Ask a run to stop |
| `fetch` | `fetched` | One evidence array |
| `open_session` | `session` | Keep an experiment ready for live actions |
| `step` | `observation` | Apply one action to one case |
| `close_session` | `session` | Release it |

Any request can instead get an `error` with a stable `code`:

`invalid_request`, `unknown_model`, `digest_mismatch`, `too_large`, `invalid_bundle`, `incompatible`,
`not_prepared`, `too_many_trials`, `unknown_trial`, `run_mismatch`, `busy`, `not_held`, `no_session`,
`stale_update`, `unknown_case`, `sealed_case`, `action_out_of_bounds`, `unscorable`,
`worker_failure`, `evidence_limit`, `evidence_full`.

### Stopping

`cancelled` means the request was **heard**. Nothing has stopped yet. The work is over when its `executed`
reply arrives with `cancelled: true`, and until then `status` says `cancelling`.

| `state` | Means |
| --- | --- |
| `idle` | Known, with nothing queued or running |
| `queued` | Accepted, and waiting behind other work |
| `running` | Computing |
| `cancelling` | A cancel was heard, and the work has not ended |
| `unknown` | This worker has no such run |

The trial in progress finishes and is committed, or stops early and leaves nothing. It never commits
half a result. A cancel that arrives while work is queued stops it before it starts. `pending` is false
when there was nothing to stop.

`tests/experiments/test_line_protocol.py` drives a worker whose every step is slow, and checks that both
requests are answered while it computes.

## What a worker must guarantee

**Check everything itself.** Recompute every digest and check every reference before allocating
memory. Glitchlab has already checked, but a worker cannot know that.

**Start each trial clean.** No edit may leak into another trial, another case, or the untouched
readings. Running trials in any order gives the same results.

**Run each trial once.** A repeated `execute` returns the stored receipt. A new attempt after a
restart may compute it again. If the results differ, Glitchlab keeps the first one, records the
conflict, and tells the person.

**Fail out loud.** A trial that cannot run gets a receipt with `status: "failed"` or `"unscorable"`
and an `error`. It is never skipped, and a default never stands in for a missing measurement.

**Never score a partial vocabulary.** If only the top scores are available, the trial is unscorable.

**Keep held-out cases sealed.** `step` refuses them unless the session was opened with
`mode: "evaluate"`.

**Say what it is.** `simulated` is true for anything but a real model. Glitchlab carries it into
every view and export.

## Receipts

A receipt holds the trial, what was actually changed (with digests of the state before and after),
raw measurements, the reward with its components, and references to any arrays kept. Every byte of it is
specified in [Receipts and digests](receipts.md).

Reward can be recomputed from `measurements` alone. Glitchlab does so for every receipt and live step,
and a reward that does not follow is shown as disputed and used for nothing.

Arrays stay on the worker until fetched. Glitchlab fetches them right after each receipt, so a worker
may drop old ones when memory runs short.

## Where a hook goes

`point` names a moment inside one visit to one layer. Two are standard:

| `point` | The state | An edit there |
| --- | --- | --- |
| `mix_output` | What the layer's mixing step (attention, or another token mixer) produced at this position, before it is added to anything | Changes this layer's update, and everything after |
| `residual_after_layer` | The residual stream once the layer has finished with it, including its own addition | Changes the next visit, and nothing in this one |

- A hook at token *p* sees and changes only position *p*. Later positions can pick the change up in any
  later mixing step. Earlier positions never can.
- On a repeated layer, pass *n* means its *n*-th visit. The hook fires on that visit alone.
- A hook fires after everything upstream is done, including other edits. So an edit at layer 4 starts
  from a state that an edit at layer 2 already changed.
- Edit and capture at one place: the edit goes first, and the capture sees the new state.
- An edit after the readout position, or at the last visit of a token that is not read, cannot move the
  scores. It is allowed, and the trial says it did nothing.

Offer only points whose placement is exactly this. A model with a different one should give it a new
name and say in `description` where it is. If a layer normalizes the mixing output before adding it, for
example, that is a different point.

`describe` lists which points exist at which layers and passes. A payload that names any other is refused
at `prepare` with `incompatible`, and `details` names each site. Never move an edit to the nearest point.

## Interruption

1. The connection drops. The run becomes *interrupted*. Nothing already received is lost.
2. Someone presses Resume. Glitchlab sends `prepare`, then `status` with the same run ID.
3. It stores any receipts that it had missed, then asks only for trials with no result.

A worker that restarted answers `known: false`, and the run continues from Glitchlab's own record.

## Live sessions

A session is for a person, a search, or a learned controller. They all send the same `step`:

```json
{"type":"step","session_id":"…","update":7,"case":"case-…","condition":"edit","seed":0,
 "settings":{"edit-…":{"value":0.5,"sites":["l2p2-…"]}}}
```

- Each step starts from the original input, so actions do not accumulate.
- `update` must increase. A late message with an old number is refused with `stale_update`, so a fast
  slider cannot apply moves out of order.
- Values and sites follow the same limits as a trial.
- A worker may hold only `max_sessions` at once, and answers `busy` past that. Glitchlab then closes its
  own most idle session, which reopens by itself if someone uses it again.
- The `observation` has the same measurements and score as a receipt.

Over HTTP, `POST /api/experiments/sessions/{id}/steps` does the same thing. A program that wants to
act should use it with its own `actor` name, and its steps are recorded beside everyone else's.

## Checking a worker

```bash
uv run glitchlab-experiment conform --worker lab
```

This runs a set of experiments against any configured worker and checks the guarantees above. It uses
only the protocol, so it works for a worker written in any language.
