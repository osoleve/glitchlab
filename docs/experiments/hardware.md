# What the hardware side needs

Glitchlab is finished up to the edge of the model. To run a real one, someone with the machine needs
to supply one class, described in [Worker](worker.md): `models`, `tokenize`, `token_text`, and `run`.
Everything else, including objectives, controls, retries, and live play, is already written and
tested against the toy model.

None of this has been run on real hardware. The notes on the decoder come from reading its source.

## What each call needs

| Needed | Why | In the 24-layer recurrent decoder today |
| --- | --- | --- |
| Exact tokenizer, with no template | Words are located by token | Available |
| Full next-token scores, as FP32 | Word groups and side effects use the whole vocabulary | Available for the last token |
| Read a state at any token, layer, and pass | Patching takes its source from one | Debug steps return states for every layer visit |
| Change a state at any token, layer, and pass | The edit itself | **Partly.** Only an added vector, and only at the end of passes 1 to 3 |
| Start again from the untouched input | Trials must not affect each other | One saved prefix, which does not include the last token |
| A digest of the checkpoint and the tokenizer | A payload names the exact model | `glitchlab-experiment digest` works it out. See [the recipe](receipts.md#naming-a-checkpoint-and-a-tokenizer) |

The gap that matters is the fourth row. With only end-of-pass edits, a worker can honestly offer the
last repeated layer on each pass and nothing else. It should list just those sites, and the canvas
will show just those squares. Adding a residual edit after any layer opens the rest.

Moving toward a source needs no new kernel. It is an added vector, `strength × (source − target)`,
worked out from two captured states.

## Suggested order

1. **Describe and tokenize.** List one checkpoint, its sites, and its digests. Glitchlab can then
   compile payloads for it, even before it can run them.
2. **Untouched readings.** Return full scores with no edit, and match the decoder's own output.
3. **Capture, then self-patch.** Write a state back where it came from. Scores must not move by more
   than the tolerance.
4. **One edit at one site.** Run the bass example with its sites changed to ones that exist.
5. **Conformance**, as below.
6. **Speed.** Save the prefix before the earliest edited token, and run from there.

## Decisions to make there

- **Precision.** States are BF16. Say so in `numerics`, and choose `control_tolerance` from measured
  self-patch differences, not from hope.
- **Rounding an edit.** Interpolate in FP32, round once when writing the state, and record the digest
  of what was actually written.
- **Repeatability.** Report whether two runs of one trial are bit-identical. If they are not, replay
  will say so each time.
- **Score ceiling.** The decoder caps its scores smoothly before returning them. Use those scores as
  they are, and mention the cap in the model's description.
- **Kernel routes.** Use the same one for untouched and edited runs. A different prefill path can
  change low bits, and that would look like an effect.
- **Memory.** Full evidence for one trial is two score vectors of 200,058 numbers, or 3.2 MB as
  stored. Keep scores only unless the arrays are wanted.

## Tests that need the machine

These cannot be checked here:

- [ ] `glitchlab-experiment conform --worker <name>` passes.
- [ ] Untouched scores equal the decoder's normal output for the same tokens.
- [ ] Self-patching is exact, or within a measured tolerance, at every listed site.
- [ ] An edit at one token leaves the states of earlier tokens alone.
- [ ] An edit at the final visit changes only the token it is on.
- [ ] Results match after a restart, and with trials in another order.
- [ ] Saving and restoring a prefix gives the same scores as starting over.
- [ ] Killing the process partway leaves a run that resumes and matches an uninterrupted one.
- [ ] Each point sits [exactly where its name says](worker.md#where-a-hook-goes). Edit one place, and check
      which states move and which do not.
- [ ] States written back are rounded once, and the digest is of what was written.
- [ ] `status` and `cancel` are answered in well under a second during the slowest step.
- [ ] A cancel really ends the work, and the device is idle once `executed` arrives.
- [ ] Two execution paths, such as cached and full prefill, agree within a tolerance you measured. Their
      digests may differ.
- [ ] The evidence Glitchlab predicts is what the worker keeps.
- [ ] Time per live step is short enough to feel direct. Around 100 ms is a good target.
- [ ] Memory stays flat over a few thousand trials.
