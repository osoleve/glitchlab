# The bank experiment

Two edits to one sentence, to see whether a later layer can undo an earlier change in what a word means.

Gemini built the original on a blank canvas while reviewing Workbench. **These files are a
reconstruction**, made from its written description. Its own graph and payload were not available here.
Nothing was tuned to match its numbers.

Everything here comes from the simulated [toy network](../toy-model.md), so it says nothing about a
language model.

| File | What it is |
| --- | --- |
| [`two-edits-one-word.json`](../../../examples/two-edits-one-word.json) | The editable graph. In the app: **Open → Two edits, one word** |
| [`what-it-read.payload.zip`](what-it-read.payload.zip) | The first run's payload |
| [`after-the-layer.payload.zip`](after-the-layer.payload.zip) | The second run's. Only the later edit's point differs. |
| [`numbers.json`](numbers.json) | Every cell of both runs, in full precision |

`uv run python scripts/build_bank_fixtures.py` rebuilds all but the graph, and
`tests/experiments/test_bank.py` checks them.

## The setup

| | |
| --- | --- |
| Target | `Ada robbed the bank and found the`, tokens 260 297 270 **324** 279 320 **270** |
| Source | `Ada fished the bank and saw the`, tokens 260 301 270 **324** 279 319 **270** |
| α, *Change the meaning* | Moves `bank` (index 3) toward the source, at layer 2, pass 1, after the layer |
| β, *Turn down the later read* | Turns down the last `the` (index 6), at layer 4, pass 3 |
| Watched | The last token at layer 5, pass 1, after the layer |
| Words | River: shore, stream, mud, reeds, current. Money: cash, loan, vault, coins, teller. Food: bread, soup, lemon, butter. |
| Trials | 15 combinations, plus untouched and self-patch |

The description left some things open. These were inferred:

- The objective. River − Money should match the source, with weight 1, and change in unrelated words
  costs 0.1.
- Food is measured and is in no goal.
- Full score vectors are kept, the seed is 151, and the titles were made up here.

The first run's corner reward came out as 2.106329372007, which is what Gemini reported, to all twelve
decimals.

## What happens

River − Money, in nats. Each group's score is the log-sum-exp of its words' logits.

**What it read** (`mix_output`)

| β \ α | 0 | 0.25 | 0.5 | 0.75 | 1 |
| --- | ---: | ---: | ---: | ---: | ---: |
| **1** | −4.4892 | −4.1404 | −3.7472 | −3.2979 | −2.7797 |
| **0.5** | −4.7416 | −4.3843 | −3.9776 | −3.5078 | −2.9591 |
| **0** | −4.8865 | −4.5247 | −4.1106 | −3.6290 | −3.0625 |

**After the layer** (`residual_after_layer`)

| β \ α | 0 | 0.25 | 0.5 | 0.75 | 1 |
| --- | ---: | ---: | ---: | ---: | ---: |
| **1** | −5.3081 | −4.9627 | −4.5490 | −4.0410 | −3.3999 |
| **0.5** | −4.9128 | −4.5536 | −4.1404 | −3.6573 | −3.0843 |
| **0** | −4.8865 | −4.5247 | −4.1106 | −3.6290 | −3.0625 |

The bottom rows are the same experiment, since β = 0 does nothing. They match exactly.

Now the interaction, *f*(α, β) − *f*(α, 0) − *f*(0, β) + *f*(0, 0):

**What it read**

| β \ α | 0 | 0.25 | 0.5 | 0.75 | 1 |
| --- | ---: | ---: | ---: | ---: | ---: |
| **1** | 0 | −0.0130 | −0.0339 | −0.0662 | −0.1146 |
| **0.5** | 0 | −0.0044 | −0.0119 | −0.0236 | −0.0416 |
| **0** | 0 | 0 | 0 | 0 | 0 |

**After the layer**

| β \ α | 0 | 0.25 | 0.5 | 0.75 | 1 |
| --- | ---: | ---: | ---: | ---: | ---: |
| **1** | 0 | −0.0164 | −0.0169 | +0.0096 | +0.0841 |
| **0.5** | 0 | −0.0025 | −0.0035 | −0.0019 | +0.0045 |
| **0** | 0 | 0 | 0 | 0 | 0 |

At the corner it goes from −0.1146 to +0.0841. So where the later edit lands decides whether the two
together fall short of adding up, or go past it. The second run also changes sign inside itself, between
α = 0.5 and 0.75 at β = 1.

Gemini's table had −0.12 for the first corner. That was added up from rounded entries. In full precision it
is −0.1146.

Neither edit undoes the other, and no cell prefers River. Turning down what the layer read helps River a
little, and turning down the finished state hurts it.

## One cell by hand

The corner of the first run, α = 1 and β = 1:

| | Trial | River | Money | River − Money |
| --- | ---: | ---: | ---: | ---: |
| Both edits (1, 1) | 16 | 5.835073987 | 8.614743653 | −2.779669666 |
| Only α (1, 0) | 6 | 5.617879293 | 8.680342446 | −3.062463153 |
| Only β (0, 1) | 12 | 4.779568287 | 9.268744632 | −4.489176345 |
| Neither (0, 0) | 2 | 4.480677003 | 9.367199559 | −4.886522556 |

    −2.779669666 − (−3.062463153) − (−4.489176345) + (−4.886522556) = −0.114552724

River in trial 16 comes from its five logits:

    log(e^4.633280 + e^4.412558 + e^4.169952 + e^3.938288 + e^3.706624) = 5.835074

In the app, pick *River − Money* and **Interaction**, click the corner, and open **Raw token scores**.

The **reward** at this corner is another number, +2.106329. It is how much closer the edit brought River
− Money to the source's, minus the price of moving unrelated words.