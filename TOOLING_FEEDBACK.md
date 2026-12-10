# Feedback on gsr-tooling after rewriting the vault with it

The vault's leaves were rewritten as `gsr schedule` programs ([vault.gsr](vault.gsr)), with a small compiler around
the tool ([gsrc.py](gsrc.py)). Tool version: gsr-tooling 9491f6f. Numbers in the table are bytes of the leaf.

## Result

| Leaf | By hand | Scheduled | + one OP_TX per leaf | + shorter data tweak | + wallet without `start` | + second review | + root in the internal key |
|---|---:|---:|---:|---:|---:|---:|---:|
| hot_key | 38 | 38 | 38 | 38 | 37 | 37 | 37 |
| recover | 45 | 45 | 45 | 45 | 45 | 44 | 44 |
| recover_fee | 84 | 84 | 84 | 84 | 84 | 83 | 83 |
| withdraw | 61 | 61 | 54 | 19 | 19 | 19 | 19 |
| withdraw_fee | 100 | 100 | 93 | 58 | 58 | 58 | 58 |
| trigger | 125 | 122 | 114 | 112 | 112 | 112 | 81 |
| partial | 152 | 151 | 130 | 129 | 129 | 127 | 96 |
| rl_spend | 189 | 147 | 133 | 97 | 82 | 82 | 82 |
| rl_new_period | 214 | 171 | 150 | 114 | 81 | 81 | 81 |
| merge_trigger | 208 | 188 | 188 | 178 | 178 | 176 | 145 |
| merge_recover | 129 | 110 | 110 | 110 | 110 | 107 | 107 |
| merge_recover_fee | 169 | 149 | 149 | 149 | 149 | 146 | 146 |

- template (43) did not change. `start` is the period's start height, part of the first version's wallet state.
- The second review found: read `in.spk` in partial's second OP_TX, count the merge allowance down with OP_SUB
  instead of summing and comparing, compare the hash of the recovery address.
- The last column puts the unvault tree's root in the vault output's internal key, where the triggers read it
  with the same OP_TX call instead of pushing 32 bytes.
- The steps are cumulative. "Scheduled" is not scheduling alone: the source names each value once, so the wallet
  leaves push N once and use one OP_TX for the input and output fields, and the merge leaves got a shorter loop step
  and use one OP_TX for input m and output m.
- hot_key's byte in the wallet column comes from ending with CSV, not from the wallet.
- Full vault: 2,254 / 2,270 WU (hot / cold) by hand, 2,168 / 2,225 now. Wallet spend 876 to 769 WU, new period 936
  to 796.
- A beam of 10,000 saves at most 1 byte per piece (checked on the "shorter data tweak" version), so the search itself is not the
  bottleneck.

Most of the bytes came from the design, not from the search: fewer OP_TX calls, a derived constant, a constant
read from the internal key, a hash that commits to less, state that was not needed. The tool made each of these a one-line experiment, and that is its main
value.

## What helped

- Naming values. Duplicated work (a second push of N, a second hash of `start`) becomes visible and is shared.
- `--verify`. It allows results to be kept in a lock file and rechecked in 0.5 s for all leaves. (The lock file
  itself is not locked: two compilations at once can drop each other's new entries, which are then computed again.)
- Comparing layouts of the merge loop's step: of eight, four hit the panic below and four scheduled; the best is
  6 bytes against 8 by hand.
- `gsr compress` found a better macro tree for the loop: 33 bytes, against 39 for the hand-written doubling tree with
  the same step.

## Bugs and gaps found

1. **Panic with an altstack input that is kept.** `in a | b`, `out c | b`, `c = a b : ADD` panics at
   `src/schedule.rs:502`. `fetch` runs `FROMALTSTACK DUP`, so the extra copy lies between the operands and is
   consumed. `FROMALTSTACK DUP TOALTSTACK` would keep it on the altstack (not tested).
2. **OP_TX results are only counted.** `aout ain to = : 0x000000110403 TX` has two names swapped and passes
   `--verify`. This is the easiest way to write an insecure script with the tool.
3. **Output is not input.** `--asm` prints data of up to 8 bytes as decimals (`7737577197991387476` is "TapTweak",
   `8273` is 0x5120), and no command turns such text back into hex.
4. **CAT is not associative for the check.** `CAT(CAT(a, b), c)` and `CAT(a, CAT(b, c))` are the same bytes, and so are
   sums, but the author must try each form.
5. **`gsr compress` misses a tree.** Sixteen copies of the 11-byte step: it finds 2·4·2, and 4·4 is 2 bytes smaller.
6. **`gsr check` stops at `OP_TX` over all inputs**, so it says nothing about the stack of the merge leaves.
7. Layouts between pieces are not checked: `out q p` followed by `in p q` joins silently.

Since 9491f6f, gsr-tooling's main has fixed the panic (1) and added `gsr asm` (3) in 5585144, and added `gsr build`
(from 8cc79b0), which compiles a leaf from source with constants, functions and loops.

## What to build, in order

Each item says what would show that it works.

1. **Fix the panic** (1). Test: the three-line program above, and a fuzz test over small programs with altstacks.
2. **OP_TX fields by name**: `ain aout to = tx in.amount out.amount out.spk`. Bind names to fields, build the selector,
   know the push order, reject mixed scopes. Then **merge OP_TX calls** whose selectors can be combined, and try each
   field in each call (moving `in.spk` to the other call saves 2 B in partial). Test: withdraw
   with two calls comes out at the size of the one-call form.
3. **Parameters and functions**: `leaf trigger(hot: 32, max_fee, cooldown)`, `fn p2tr(k r) -> spk`.
   Byte parameters need only a length to schedule. Filling them in must check that length (my first version turned a
   longer script into an anyone-can-spend leaf) and run `gsr check` on the final bytes.
4. **`gsr build file.gsr`**: expand, schedule, join, compress, check, and write a lock file plus a readable listing. The
   check must cover the whole leaf, so `asm` pieces and loops need a declared stack effect and adjacent layouts must
   agree. Loops: `repeat n` with a guard, with the layout carried by the loop left to the search.
5. **`require` lines**: conditions without saying which becomes a VERIFY and which is the final true item. The tool
   picks the one without a VERIFY form, or a leftover CSV operand (1 byte each in hot_key and the wallet).
6. **Free orders**: `in {d sig}` for witness items, and associativity of CAT, ADD and MUL in the check and the search.
7. **`gsr explain`**: bytes per source line. The 33-byte push of N in four leaves would have been the first line. Add
   lints: a repeated push, two OP_TX calls that merge, an input or a check that cannot change the outcome.
8. **Report varops next to bytes.** Smaller scripts have smaller budgets. The wallet spend went from 56% to 77% of a
   per-input budget of (50 + witness) × 10,000 while its varops barely changed. Take a limit as an option.
9. **`gsr mutate`**: drop or weaken each check of a program and rebuild. Run by hand, this found checks that no test
   covered (CSV hidden by BIP 68, the wallet's state check, the witness item counts).

## Writing small, readable protocols

1. Write the leaf as named steps first and look at the biggest pushes. Read a constant or derive it: a NUMS key as
   `0 SHA256` costs 2 bytes, not 33, and a constant can also sit in the output's internal key (see below).
2. Use one OP_TX per leaf where the scopes allow it. Each further call costs 8 bytes.
3. Commit to what can vary. The data tweak's hash need not include a constant key.
4. Ask of each state field and check what breaks without it. The wallet's `start` did nothing once CSV was there.
5. Store what is left rather than what was spent, and count an allowance down: OP_SUB then fails by itself.
6. End on a check that has no VERIFY form, or on a leftover true value.
7. Let the one-item rule check that a loop consumed everything, but pin the witness item count before the loop.
8. Cut long leaves where few values are live, at most about 15 operations per piece.
9. Keep negative controls in the same file, differing from the real leaf in one line.
10. Judge by the WU of complete spends on equal shapes, and keep construction changes apart from scheduling gains.

## Design options not adopted

They change transaction shapes or trade-offs. Each was measured on regtest on the version of the leaves it was found
on; the effect is the difference it made there.

| Option | Effect | Cost |
|---|---|---|
| Merge by total input amount instead of a scan | merge_trigger −65 B, merge_recover −61 B; no loop, anchor or bound | one merge group per transaction, fixed output index, fewer free fee inputs |
| Follower leaf: other members check that input 0 runs the merge | about −190 WU per extra coin | the group moves on input 0's signature; no ANYONECANPAY |
| Optional signature: one leaf for keyless and fee-inside | fees-from-inside paths −62 WU each | keyless 2/1 spends +42 / +10 WU |
| HASH160 instead of SHA256 of the recovery address | recover and recover_fee −12 B each | 160-bit hash |
| Merge index m from nSequence | merge_trigger about −5 B, keyless merged recovery −8 WU per extra coin; no padding check | a group anchored at m > 0 needs coins m blocks older |
| sha256(d) instead of d in the trigger's witness | −3 WU per trigger | d is public only at withdrawal |
| Template hash in the internal key | template −22 B; fixed template vault −22 / −44 WU | no longer Wang's construction |

Smaller encodings not taken: a 4·4 macro tree for the merge loop (2 B; bug 5 above); output m read in the OP_TX call
that starts the scan (2 B per merge leaf, but the stack moves are then hand-written); `partial` with its two outputs
swapped (1 B).
