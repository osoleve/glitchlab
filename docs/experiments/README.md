# Activation experiments

Ask a question about a model's insides on the canvas, try it by hand, run every variation, and hand
the whole thing to another machine as a file.

| Page | For |
| --- | --- |
| This one | Using it, how it fits together, and what it cannot do |
| [Payload](payload.md) | The file format |
| [Worker](worker.md) | Writing a worker for real hardware |
| [Receipts and digests](receipts.md) | The exact bytes behind every result |
| [Toy model](toy-model.md) | The network that runs by default, in full |
| [Hardware](hardware.md) | What a real model's worker still needs, and what to test there |
| [The bank experiment](bank/README.md) | Two edits at once, worked through by hand |

Everything runs today against a small simulated network. Its numbers are really computed, but its
word meanings were written by hand, so **they say nothing about a language model**. Every screen and
export from it is marked *Simulated*.

## Try one

1. Open the app, press **Open**, and pick **Lexical ambiguity patching**.
2. Press **Play** on the last card and drag the strength. The state at “bass” in “Mira played the
   bass.” moves toward the same state in “Mira caught the bass.” Instrument words fall and fish words
   rise.
3. Press **Random push**. The state moves just as far in a random direction, and much less happens.
4. Press **Run**. Results appear as they arrive, along with checks that the setup itself is sound.
5. Go back to the canvas. On **At “bass”**, drag across the grid to test more layers and passes, then
   run it again.
6. In **History**, tick both runs and compare them.

No single square flips the answer. The best one, layer 2 on pass 2, ends almost level (7.2 for
instruments, 7.0 for fish). Select every square, set **Several sites** on the edit to *Edit all at
once*, and fish win, 7.9 to 6.2.

**Steering a word's meaning** uses the same cards to ask something else. It learns a direction from
three pairs of sentences, tests it at every layer and pass on sentences it has not seen, and keeps
two more sealed for the end.

**Two edits, one word** changes what “bank” means early on, and turns down what a later layer reads. See
[Two edits at once](#two-edits-at-once).

To start from nothing, choose **Open → Empty graph**. Each card says what it is missing.

## The cards

| Card | Decides |
| --- | --- |
| **Model under study** | Which model and tokenizer |
| **Cases** | Which inputs, and whether they are for searching or sealed for a held-out test |
| **Activation site** | Which token, layers, and passes |
| **Edit activation** | Move toward a source, add a direction, or turn the state down |
| **Contrast direction**, **Direction from numbers** | The direction to add |
| **Word group** | Next words that count as one answer |
| **Compare word groups** | What the gap between two groups should become |
| **Side-effect price** | What unwanted change costs |
| **Limit** | What is not allowed at any price |
| **Objective** | Combines goals, prices, and other objectives into one reward |
| **Watch activation** | Somewhere to measure without editing |
| **Experiment** | Which settings to try, which controls to add, and what evidence to keep |

Cases accept any text or list, so templates, datasets, folds, and completions can all feed them.
Experiment cards also work inside saved workflows, and their fields can become ports.

These parts are kept separate on purpose. Changing how settings are chosen keeps the *question* the
same. Changing what is measured, edited, or rewarded makes a new one. Glitchlab tracks that with two
digests, shown under **Payload**.

## Reading the reward

Each goal names the gap it wants between two word groups. The distance is the weighted size of every
miss, so 0 means all goals are met. The reward is the distance before the edit minus the distance
after, minus prices:

- **0** is what leaving the model alone scores.
- **Positive** means the edit moved scores toward the goals by more than its side effects cost.

Only gaps count. Raising every score equally changes nothing. If two sets of groups are never
compared with each other, they can drift apart for free, and the Experiment card says so.

Every reward is shown with its parts, and Glitchlab recomputes each one from the worker's raw
measurements. The exact sums are in [Objective](payload.md#objective). A reward that does not follow
from its measurements is marked **disputed**, with both numbers and the reason. It is left out of every
ranking, average, plot, and search. [How that works](receipts.md#checking-the-reward).

The reward and a gap such as *River − Money* are different numbers. The gap is measured. The reward says
how much closer an edit brought it to what you asked for.

## Two edits at once

With two edits in an experiment, **Results** opens on a grid of both strengths. Pick what to show, and how
to read it:

| View | Value in each cell |
| --- | --- |
| **Raw** | What was measured there |
| **Change from baseline** | The same, minus the cell where both strengths are 0 |
| **Interaction** | *f*(α, β) − *f*(α, 0) − *f*(0, β) + *f*(0, 0) |

An interaction of zero means the two edits simply add up. Otherwise it is how far they depart from adding
up, on the scale you chose. Pick another scale and it can change, sign included. It does not
say which path inside the model carried the effect.

- Click a cell, or walk the grid with the arrow keys, to see the four trials behind it and the sum.
  **Raw token scores** goes one level further down.
- A thick line runs between neighbors with opposite signs.
- **Beside** puts another run of the same experiment next to this one, on one color scale.
- Cells with no number say why. A real zero always shows as 0.
- With several cases or repeated draws, each matched set of four is worked out before averaging, and the
  cell says how many sets were complete.
- With three or more edits, choose which two to show. The others are held at the strength you see
  listed, starting from 0.
- The untouched and self-patch controls sit outside the grid.

**Play** has a pad for the same two strengths. It draws only the points you visited. If an interaction
needs a point you have not visited, a button offers to measure it.

## Controls

| Control | Question it answers |
| --- | --- |
| Self-patch | Does writing a state back onto itself change anything? It must not. |
| Strength 0 | The same, for the edit itself |
| Random push | Would any change of this size have done it? |
| Held-out cases | Does the setting work on inputs nobody tuned it on? |

Random pushes run at every strength, and each keeps its direction as the strength grows. The verdict
compares them with the best setting. Held-out cases get no trials, and Play refuses them until you
freeze a setting. The number of times they have been opened for a question is shown with the result.

## Play, search, and other programs

Dragging a slider, a search, and a program of your own all send the same action to the same place,
and it is all recorded. Any recording can be stepped through offline or repeated and compared with
what happened the first time.

Two searches are built in: random settings, and climbing from where you are. To write another
controller, open a session and send actions over HTTP:

```
POST /api/experiments/sessions              {"experiment_digest": "…", "worker": "toy-float64"}
POST /api/experiments/sessions/{id}/steps   {"case": "…", "settings": {…}, "actor": "my-controller"}
```

Each reply has the measurements and the reward with its parts. Actions outside the experiment's
limits are refused, so a controller cannot wander off the question. Each step starts from the
original input, so this is a one-step environment. There is no learned controller yet.

## From a terminal

```bash
uv run glitchlab-experiment compile examples/lexical-ambiguity-patching.json -o bass.zip
```

```bash
uv run glitchlab-experiment show bass.zip
```

```bash
uv run glitchlab-experiment run bass.zip -o bass.run.zip
```

`digest` names a model's files by their contents. `read` prints an exported run, `compare` sets two side
by side, and `conform` checks a worker.

## How it fits together

```
canvas ──► fragments ──► compiler ──► payload ──► worker ──► receipts ──► results
           authoring.py  compiler.py  bundle.py   worker.py  library.py   results.py
```

| Part | Knows about |
| --- | --- |
| Nodes in `catalog.py`, `authoring.py` | What a person meant. Emits plain descriptions, never tensors. |
| `compiler.py` | Turning one experiment into exact tokens, sites, settings, and trials |
| `schema.py`, `bundle.py`, `canonical.py` | The file format. Imports nothing from the app. |
| `runner.py`, `sampling.py`, `scoring.py` | What an experiment means, for any model |
| `worker.py`, `activation_engine.py` | The protocol, and the four calls a real model must supply |
| `toy_engine.py`, `toy_model.py` | The simulated model. Nothing else mentions it except the default worker list. |
| `library.py`, `bench.py` | The record of runs and sessions, and resuming them |

To move a graph itself, press **Download this graph** in the top bar, and open the file from **Open →
Open a graph file** on the other machine. An exported run also carries its graph: import it under
**History**, then press **Open graph**.

Runs, recordings, payloads, and kept arrays live in `experiments/` inside the state directory
(`.glitchlab` by default). Editing or deleting a graph does not touch them.

### Decisions

**Nodes describe and the compiler decides.** A node sends a small tagged description down an ordinary
wire. That is why folds, workflows, and promoted fields work with no special cases, and why the
canvas can check an unfinished graph without running anything.

**There is one Experiment node, not one per kind of study.** Patching, steering, and ablation differ
only in what is wired into it. The format lists operations, and a worker says which it supports.

**The payload carries its own trial list.** A worker does not plan. It can be simple, and two workers
cannot disagree about what the experiment was.

**Meaning stays out of execution, and execution out of identity.** Names, questions, and layout are
kept for people and never change a digest. Machine and time are kept in the receipt and do not change
a result's digest.

**The worker measures and both sides score.** The worker returns scores, so an experiment can be
scored again under another objective. Glitchlab repeats the sum to catch a worker that scores wrongly.

**The browser gets summaries.** Full score vectors and states stay on disk, addressed by digest. A
slider move sends its settings and gets back a page of numbers.

**No new dependencies.** Canonical JSON, the graph distance, and the toy model are short enough to
read, and the numerical ones were checked by a second implementation written from the documents alone
(`tests/experiments/independent.py`).

## Limits

- Only the next-token position is scored. Groups may hold words of several tokens, but there is no
  free-running generation after an edit.
- A direction can come from contrast pairs or typed numbers. Probes, autoencoders, and learned vectors
  need their own importer.
- The distance sums over compared pairs. It gives groups with more comparisons more influence.
- Trials run one at a time on one worker.
- Results load whole into the page. That works well at about 4,000 trials, the most tried so far.
  Much larger runs will need paging.
- There is no learned controller, and the built-in searches are simple.
- There is no login. Like the rest of Glitchlab, it is for one person on their own machine.
