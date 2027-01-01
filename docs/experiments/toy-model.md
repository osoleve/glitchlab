# The toy network

`toy-recurrent-1` stands in for a real model. It is small enough to check by hand, and every number
it returns is computed. Its word meanings were written by hand, so **its results say nothing about
any language model**. It is there to test experiments, tools, and your understanding of both.

All constants are in [`toy_model.json`](../../glitchlab/experiments/toy_model.json).

## Shape

- 16 numbers per state: 12 named concepts, then 4 that carry no meaning.
- 6 layers, numbered 0 to 5. Layers 2, 3, and 4 repeat as a block 3 times, so a token makes 12
  visits: L0P1, L1P1, L2P1, L3P1, L4P1, L2P2, L3P2, L4P2, L2P3, L3P3, L4P3, L5P1.
- 381 tokens: 256 single bytes, then 125 words in file order.

## Tokens

Going left to right, take the longest known word that starts here and is not followed by a letter or
digit. If there is none, take one character as its UTF-8 bytes. Words that start a sentence have no
leading space, and most others do. Nothing is trimmed, normalized, or wrapped in a template.

A byte *b* has embedding `byte_load` on carry axis *b* mod 4, output weight `byte_load` on carry axis
⌊*b*/4⌋ mod 4, and bias `byte_bias`. A word's `embed`, `unembed`, and `bias` are in the file.

## Computation

States start as embeddings. Each visit updates every position *p* from the previous visit's states
*h*, using that layer's `step`, `gain`, `copy`, and `decay`:

    mix      a[p][i] = Σ_{q≤p} w(p−q)·h[q][i] ÷ Σ_{q≤p} w(p−q),   w(d) = 1 / (1 + decay·d)
    agree    g[i]    = h[p][i]·a[p][i]                                          (concepts only)
    push     r[i]    = copy·a[p][i]
                     + gain·(g[i] − competition·h[p][i]·Σ_{j≠i} g[j])           (concepts only)
                     + Σ_j X[i][j]·a[p][j]
    update   h'[p][i] = h[p][i] + step·r[i] / (1 + |r[i]|)

    X[i][j] = (((7i + 11j + 3) mod 13) − 6) ÷ crosstalk_divisor

`mix_output` is *a*, and `residual_after_layer` is *h'*. Both can be read and edited. An edit to *a*
changes the update that follows it.

After the last visit, the score of token *t* at position *p* is

    score[t] = score_scale · (Σ_i U[t][i]·h[p][i]) ÷ √(Σ_i h[p][i]² ÷ 16 + norm_epsilon) + bias[t]

Only addition, subtraction, multiplication, division, and square roots are used, so results repeat
bit for bit. The `float32` worker rounds every state and score to single precision as it goes.

## What to expect

“bass” starts out leaning toward music and fish equally. “played” pushes it toward music, and
“caught” toward fish. Concepts compete, so an early nudge grows. Patching the state at “bass” works
well in the middle passes. It does nothing at L5P1, because no later visit lets the last token read
it.

Everything has its own quirk: small fixed crosstalk connects all axes, so a strong edit always moves
some unrelated words. That gives a side-effect price something to act on.
