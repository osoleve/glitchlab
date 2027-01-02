# Glitchlab Workbench

[![CI](https://github.com/osoleve/glitchlab/actions/workflows/ci.yml/badge.svg)](https://github.com/osoleve/glitchlab/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

Glitchlab Workbench is a workflow orchestrator for language models that runs on your own machine. You wire prompts, models, datasets and text transformations together on a canvas, run the thing, and then you can see what every node did to get you there.

It's alpha software that I built for myself first, so don't expect Alteryx. Do expect cable ties.

> "we have alteryx at home"
>
> [img](https://github.com/user-attachments/assets/72b048df-5e6c-4361-b0b5-6cc23498cb95)

(A note on names: [Glitchlab](https://glitchlab.llc) is my research and software practice, and this is its workbench. The Python package, the command and the settings all just say `glitchlab`.)

## What's in the box

- **Cable ties!** Select some wires, tie them together and drag the ties wherever you want them. A wire can run through several ties, snipping one only frees that stretch, and tidying the graph moves the ties along with the nodes.
- **A basic loom!** Grow a text into branches, compare them, and pick the one the rest of the graph gets to see. You can write a branch yourself, ask the model for up to four at a time, or steer token by token from its ten likeliest next tokens (your model server has to return logprobs for that last one).
- **Glitchlings.** Corrupt your text on purpose with [Glitchlings](https://github.com/osoleve/glitchlings), seeded so you get the same damage every time.
- **Hugging Face datasets.** Pull in up to 10,000 rows of a dataset, with the exact commit they came from written down for you. A Select field node gets you the column you want.
- **Folds.** Save a workflow, then run it once per item in a list and carry the result forward. More on this below.
- **Typed wires.** The canvas won't connect two things that don't fit, and the whole graph gets checked again before it runs, so you find out it's broken before you've spent any tokens. Right-click a node and pick **Run to here** to run only the part you care about.
- **A completion cache.** Send the exact same request twice and the second one comes off your disk. Every result tells you whether it was a hit.
- **Experiments on a model's insides.** Pick a word, pick a layer, and drag a slider to swap what the model thinks that word means. More on this below.
- **Canvas notes and collapsible frames**, because you will not remember what that cluster of nodes was for.

A saved graph is a JSON file, and there's no node that runs arbitrary Python.

## Quick start

You'll need Python 3.12, [uv](https://docs.astral.sh/uv/) and a supported version
of Node.js (22.22.2 or later in 22.x, 24.15.0 or later in 24.x, or 26 and up).

On Windows:

```powershell
git clone https://github.com/osoleve/glitchlab.git
Set-Location glitchlab
.\run.ps1
```

On macOS or Linux:

```bash
git clone https://github.com/osoleve/glitchlab.git
cd glitchlab
uv sync --python 3.12
npm --prefix web ci
npm --prefix web run build
uv run glitchlab
```

Then open [http://127.0.0.1:8788](http://127.0.0.1:8788). Next time you only need the last line, or `.\run.ps1 -SkipInstall` on Windows.

You can poke around the canvas without a model. To generate anything, you need a server that speaks the OpenAI-style `/v1/completions` API. The starter graph looks for one at `http://127.0.0.1:8790/v1` and calls the model `model-id`, so change both to match what you're running.

**Open → Templates** has a few graphs to start from:

- **Prompt corruption A/B lab** sends a model the same prompt twice, once clean and once with typos, and lines up the answers.
- **Two-model synthesis** gets a draft from each of two models, then has one of them combine the drafts.
- **Fold-generated math worksheet** writes five questions, then assembles them into a worksheet.
- **Lexical ambiguity patching** and **Steering a word's meaning** let you mess with the inside of a (very small, fake) model. Neither needs a model server.
- **Hugging Face prompts through OpenRouter** needs no local model, just an `OPENROUTER_API_KEY`.

## Your prompt is your prompt

Completion nodes send exactly the text you gave them to `/v1/completions`. There's no chat template and nobody trims your whitespace, because to a base model a trailing space is a different prompt.

You can point them at a local server, at OpenRouter (it has its own node), or at anything else that speaks the same API.

The output is yours to trim if you want to. **Trim output at** has three settings:

- **Final sentence** cuts after the last `.`, `!` or `?` that has whitespace or the end of the text behind it.
- **Final line** cuts at the last line break.
- **After final `</think>`** throws out a thinking model's thinking and keeps the answer.

If the thing you're trimming to never shows up, you get empty text back. The untouched response stays on the result under `raw`, with a record of the trim under `postprocessing`.

## Folds, or: do that again but with the next one

A fold takes a workflow you've saved, a list of items and a starting value, which it calls the accumulator. It runs the workflow once per item and updates the accumulator each time.

To make a workflow foldable, mark one of its outputs as **Fold step** when you save it. You can also mark one input as **Current accumulator** and one as **Current item**. Any other inputs stay ordinary inputs and get the same value every time around. The node library will then have both the workflow and a `Fold · <workflow>` node.

You choose how each step updates the accumulator:

- **Replace with step result** is the fold you know from functional programming.
- **Append step text** sticks the new text on the end, with a separator you pick.
- **Collect step as list item** adds the result to a list, nested results and all.

Say you want a story one sentence at a time. Save a completion as a workflow with its prompt as the current accumulator and its result as the fold step, set it to trim at the final sentence, and use **Append step text**. If you want five of something, fold over a Range node from 0 to 5 with an empty list and **Collect step as list item**. That's how the math worksheet template works.

Every fold has a maximum number of iterations (100 unless you change it) and gives you a trace of what happened on each one. Workflow and Fold nodes carry their own copy of the workflow they use, so a saved graph still runs on a machine that's never seen it.

## Which bass is it?

"Mira played the bass." "Mira caught the bass." Same word, different bass, and somewhere inside the model there's a spot where that gets decided. So let's go poke it!

Open **Lexical ambiguity patching** and press **Play**. You get a slider. Drag it, and the model's idea of "bass" in the first sentence slides toward the one in the second, and you can watch the guitars sink and the trout come up to meet them. Click another square in the grid on the canvas to try a different layer.

They only ever get to a tie, though. There isn't a single square that turns this bass into a fish all by itself, so can you find a way to do it? (You can. I'm not telling you here.)

Then you build your own. You choose the sentences, the word, the layers, what to do to them, which answers you care about and what counts as a win, and all of that is ordinary nodes and wires. If you can't work out a good setting yourself, there's a search that'll play for you. When you like what you have, run every combination, or export it as a file that another machine can run.

You can also make two edits at once. Open **Two edits, one word** and run it: one edit changes what "bank" means early on, the other turns down what a later layer reads, and you get a grid of every combination. Switch it to **Interaction** and each square tells you how much the pair did beyond what each one does alone. Click one and it shows its work, down to the trials it came from.

It comes with the boring parts too, because "I pushed it and something happened" is not a finding. It'll check that a do-nothing edit does nothing, try random pushes of the same size to see if yours was special, and keep some sentences sealed until you've committed to a setting.

[One big disclaimer: the model in there is a toy I can fit in a JSON file. The arithmetic is real but the word meanings were typed in by hand, so you'll learn how the experiments work and nothing at all about language models. Everything it touches says "Simulated". Hooking up a real one means writing a worker, and there's a spec for that.]

The full guide is in [docs/experiments](docs/experiments/README.md).

## Settings

Copy `.env.example` to `.env` if you want to change anything. `run.ps1` loads it for you. On macOS or Linux you have to ask:

```bash
uv run --env-file .env glitchlab
```

- `GLITCHLAB_WORKSPACE`: the folder that file nodes can use. Defaults to wherever you start Glitchlab. In Glitchlab's own folder, they can only write to `runs/`.
- `GLITCHLAB_STATE_DIR`: where saved graphs and workflows live. Defaults to `.glitchlab` in the workspace.
- `GLITCHLAB_CACHE_DIR`: where cached completions live. Defaults to `cache` inside `.glitchlab`.
- `GLITCHLAB_HOST` and `GLITCHLAB_PORT`: default to `127.0.0.1` and `8788`.
- `GLITCHLAB_GLITCHLINGS_PATH`: a local Glitchlings checkout, if you'd rather use that than the installed package.
- `GLITCHLAB_ALLOW_ABSOLUTE_PATHS`: set it to `1` to let file nodes out of the workspace.
- `GLITCHLAB_EXPERIMENT_WORKERS`: other machines that can run your experiments. See [the worker docs](docs/experiments/worker.md).
- `OPENROUTER_API_KEY` and `HF_TOKEN`: only if you use OpenRouter or private datasets.
- `GLITCHLAB_KEY_DESTINATIONS`: where any other API key is allowed to go. More on this next.

API keys belong in environment variables. A graph stores the name of the variable and never the key, and it doesn't get to decide where the key is sent. You do that, with a list of variable names and the base URLs they can go to:

```bash
GLITCHLAB_KEY_DESTINATIONS=OPENAI_API_KEY=https://api.openai.com/v1,LAB_KEY=http://192.168.1.20:8000/v1
```

The URL has to match the one on the endpoint node. If you want one key to go to two places, list it twice. `OPENROUTER_API_KEY` and `HF_TOKEN` already work with OpenRouter and Hugging Face, and a server that doesn't need a key doesn't need an entry. For a private dataset token with another name, use `https://huggingface.co`.

## How did I get this output?

Every completed run comes back with a manifest: the graph itself and a digest of it, the order the nodes ran in, and the versions of Glitchlab, Python and Glitchlings that ran it. Each node adds its timing and its outputs. Completions keep the model, the provider, the parameters and the raw response, and corrupted text keeps its input, its seed and which glitchlings got to it in what order.

Runs are NOT saved to disk for you, only the completion cache is. (Experiments are the exception, every trial and every slider drag gets kept.) If you want to keep a result, end the graph with a Write file node.

## Before you run someone else's graph

This is local research software. There's no login and nothing separating one user from another, so keep it on your own machine and off the open internet.

Here's what a graph can't do. It can't send your API keys anywhere you haven't allowed. Its file nodes can't leave the workspace unless you let them, won't open `.env` files, and won't write to hidden files, your saved graphs, or Glitchlab's own code. If your workspace is the Glitchlab folder, which it is by default, `runs/` is the only place in it that a graph can write to.

It can still read the other files in your workspace, send what it finds to whatever address it names, and overwrite your ordinary files if your workspace is a folder of your own. It can also use the keys you've set up where they're allowed to go, so it can spend your OpenRouter credit or load your private Hugging Face datasets. So if somebody sends you one, read it before you run it, and set `GLITCHLAB_WORKSPACE` to a folder with nothing private in it.

## Working on it

Backend checks, from the repo root:

```bash
uv sync --python 3.12
uv run ruff check .
uv run python scripts/export_openapi.py --check
uv run python scripts/export_experiment_schemas.py --check
uv run pytest -q
```

Frontend checks:

```bash
cd web
npm ci
npm run api:check
npm run lint
npm test
npm run build
npm run test:e2e:install
npm run test:e2e
```

See [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md), and the [MIT license](LICENSE) before sending the loom anywhere adventurous.

## Guarantee

There is a version of this that works on my machine\*

\*I do not guarantee I have that version.
