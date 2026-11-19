# GSR vault

Vaults built from Tapleaf 0xC2 (GSR) opcodes on jmoik/bitcoin `gsr` @ ad6c16f, run on
regtest and measured on the transaction shapes of
[Wang 2026](https://github.com/Skyler-Cloud/Bitcoin-Vault-Comparison)
(summary on the [MIT DCI blog](https://www.dci.mit.edu/posts/bitcoin-vault-comparison)).

**Result.** The two simple GSR vaults come within 2% of CTV and TXHASH. The full vault,
which adds every feature in the plan, costs 3–4% more than CCV. When it pays its own
fees it needs fewer WU than any vault in Wang's table. All 44 required rejections are
rejected by the node. A transaction uses at most 25.5% of its varops budget.

## Results next to Wang 2026

The cost of a path is setup + trigger + hot or cold spend, in WU, with Wang's shapes:
setup 1-in/1-out, trigger 2/2, hot and cold 2/1. The fee input of each step is a P2TR
key-path spend, and the second trigger output is change. Wang's figures are copied from
his report, not re-run.

| Construction | Hot | Cold | vs. closest Wang row |
|---|---:|---:|---|
| CTV | 2,064 | 1,990 | |
| TXHASH | 2,074 | 2,008 | |
| **GSR fixed template** (template hash on Taproot) | **2,082** | **2,022** | TXHASH +8 / +14: same construction, +7 B per template check |
| **GSR indexed output** (amount + script at the paired output) | **2,084** | **2,026** | no measured counterpart; TXHASH +10 / +18 |
| Presigned | 2,139 | 2,138 | |
| APOAS | 2,139 | 2,138 | |
| CCV | 2,186 | 2,177 | |
| **GSR full** (all features below) | **2,254** | **2,270** | CCV +68 / +93 (+3.1% / +4.3%) |
| CAT (Purrfect) | 3,011 | 2,888 | |
| **GSR full, fees from inside** (1/1 every step) | **1,790** | **1,774** | different shape: no fee inputs, no change |

Each GSR full step, measured on Wang's shapes (`results/table.md` has every
transaction):

| Step | Shape | WU | Varops | Budget | Share |
|---|---|---:|---:|---:|---:|
| setup | 1/1 | 444 | 0 | – | – |
| trigger | 2/2 | 1,073 | 1,570,380 | 7,930,000 | 19.8% |
| hot: `withdraw`, keyless | 2/1 | 737 | 530,806 | 4,570,000 | 11.6% |
| cold: `recover` from unvault, keyless | 2/1 | 753 | 12,022 | 4,730,000 | 0.3% |
| trigger, fee from vault | 1/1 | 671 | 1,570,380 | 6,210,000 | 25.3% |
| `withdraw_fee` (hot key), fee from unvault | 1/1 | 675 | 1,040,868 | 6,250,000 | 16.7% |
| `recover_fee` (watchtower key), fee from unvault | 1/1 | 659 | 522,084 | 6,090,000 | 8.6% |
| `recover` from vault, keyless | 2/1 | 785 | 12,022 | 5,050,000 | 0.2% |
| `recover_fee` from vault | 1/1 | 659 | 522,084 | 6,090,000 | 8.6% |
| partial trigger + revault | 2/3 | 1,304 | 1,592,474 | 10,240,000 | 15.6% |
| partial trigger, fee from vault | 1/2 | 902 | 1,592,474 | 8,520,000 | 18.7% |
| batched trigger, two vaults + fee | 3/3 | 1,702 | 3,140,760 | 13,720,000 | 22.9% |

The varops figures are exact. `tools/varops_meter` links the node's own interpreter and
measures each input of the real transaction. The budget is BIP 440's: 10,000 × the
weight of the participating inputs and shared data, less 500,000 per 0xC2 script-path
input. Key-path fee inputs add nothing to the budget.

## Verdict

GSR is competitive.

- **Simple vaults.** Wang's TXHASH row is his CTV vault with each `OP_CTV` replaced
  by `OP_TXHASH <hash> OP_EQUAL`, with an empty field selector, so it runs on Taproot.
  That is the same construction as the GSR fixed template.
  - The gap is +8 WU hot and +14 WU cold. That matches the 7 extra bytes per template
    check: a 6-byte selector plus `OP_SHA256`, against an empty TXFS. The hot path has
    one template check and the cold path two.
  - So these measurements reproduce Wang's to within 1 WU.
  - The CTV row is P2WSH, with no control block.
  - The indexed-output vault (free fee inputs and change) has no measured counterpart
    in the report. Wang describes such a TXHASH variant only in prose.
- **Full vault.** The full vault costs 68–93 WU more than CCV. The main GSR-specific
  costs are:
  - the 71-byte DATATWEAK + TAPTWEAK fragment in each trigger, which computes in
    script the key tweaks that CCV performs inside the opcode;
  - on the cold path, a 32-byte deeper control block, because keyless `recover` shares
    the unvault tree with the keyed fee leaves.

  Wang gives no per-step CCV figures, so the gap is not split further.
- **What the extra bytes buy.** For those bytes, the vault does what Wang found the
  others cannot:
  - it forces the remainder to be revaulted, which TXHASH cannot;
  - it pays the trigger fee from the vault and the recovery fee from the unvault
    output, bounded by `max_fee`, which CCV cannot;
  - it takes free fee inputs and change in every step;
  - it fixes the withdrawal address at trigger.
- **Batching.** Batched triggers pair each input with the output at its own index, so
  the half-spend is rejected. The test's negative control shows the same leaf, pointed
  at output 0 instead, accepting a half-spend that pays half the funds as fees.
- **Fees from inside.** When the vault pays its own fees, a hot path costs 1,790 WU, 13%
  below CTV's 2,064. A template vault such as CTV can also drop the fee input, but only
  with a fee fixed at setup. Here a key holder chooses the fee at broadcast, up to
  `max_fee`.
- **Varops.** The varops budget never binds. The most expensive step is a trigger:
  three 500k elliptic-curve operations, using 20–25% of its budget.
- **Limit.** This vault does not consolidate several vault UTXOs into one successor.
  Same-contract consolidation up to a fixed number of inputs is expressible today but
  not built. Only fan-in across different contracts needs a new primitive (see the
  `OP_FORWARDAMOUNT` section).
- **Security review.** An independent review of the first version found two
  fund-draining holes and one leak, each fixed and tested (see the Security section):
  - chained partial triggers;
  - rate-limit periods that accumulate;
  - a keyless `max_fee` allowance that anyone could take.

## Constructions

All leaves are 0xC2 and the internal key is the BIP 341 NUMS point `N`. Scripts live in
[gsr_vault.py](gsr_vault.py). Selectors are the six-byte version-0 OP_TX selectors.
`PAIR` is `00 00 00 11 04 03`, which returns the current input's amount, then the amount
and scriptPubKey of the output at the current input's index.

### A. Fixed template (port of chapter 1)

```text
vault, cold:  <00 57 03 22 20 03> OP_TX OP_SHA256 <h> OP_EQUAL      # 43 B, TemplateHash-like
hot:          <144> OP_CSV OP_DROP <H> OP_CHECKSIG                  # 38 B
```

The trigger template fixes:

- two inputs, with both sequences;
- the unvault output;
- a change output with a fixed amount and script.

Only the fee input's outpoint and amount are free, so the fee is the fee input's amount
minus that fixed change.

### B. Indexed output (port of chapter 2)

```text
vault, cold:  <PAIR> OP_TX <next_spk> OP_EQUALVERIFY OP_EQUAL       # 45 B: the full amount at the paired output
hot:          <144> OP_CSV OP_DROP <H> OP_CHECKSIG
```

The original required current input index 0. The port drops that check: CURRENT-index
pairing already ties each input to its own output. The original's "covenant moved off
input 0" case is still rejected, because the moved input's paired output is then the
change.

### C. Full GSR vault

Vault `V = {trigger, {partial, {recover, recover_fee}}}`. Unvault output
`U(d) = P2TR(TAPTWEAK(DATATWEAK(N, d), r_U))` with
`r_U = root{withdraw, {recover, {withdraw_fee, recover_fee}}}`, so the withdrawal
destination `d` lives in the unvault output's internal key.

```text
trigger  (125 B)  # witness: <d> <sig>
  <H> OP_CHECKSIGVERIFY <6> OP_CSV OP_DROP                                           # hot key; vault output >= 6 blocks old
  <00 00 20 00 00 00> OP_TX OP_TUCK OP_SWAP OP_CAT OP_SHA256 OP_SWAP OP_TWEAKADD   # K = DATATWEAK(N, d), N = own internal key
  OP_DUP <r_U> OP_CAT TAG(TapTweak) OP_SWAP OP_CAT OP_SHA256 OP_SWAP OP_TWEAKADD     # Q = TAPTWEAK(K, r_U)
  <5120> OP_SWAP OP_CAT                                                              # spk of U(d)
  <PAIR> OP_TX 3 OP_ROLL OP_EQUALVERIFY                                              # paired output is U(d)
  <max_fee> OP_ADD OP_LESSTHANOREQUAL                                                # in <= out + max_fee

partial  (152 B)  # witness: <d> <sig>; as trigger, then
  ... <00 10 01 00 00 00> OP_TX OP_ADD                    # j = input_count + current index
  <00 00 00 03 00 03> OP_TX                               # output j: revault amount, spk
  <00 00 00 10 08 00> OP_TX OP_EQUALVERIFY                # revault spk == this input's spk
  OP_ADD <max_fee> OP_ADD OP_LESSTHANOREQUAL              # in <= unvault + revault + max_fee

withdraw (61 B)   # no witness; keyless, keeps the whole amount
  <144> OP_CSV OP_DROP
  <PAIR> OP_TX                                            # [in out d], d read from the paired output
  <N> OP_TUCK OP_SWAP OP_CAT OP_SHA256 OP_SWAP OP_TWEAKADD
  <00 00 20 00 00 00> OP_TX OP_EQUALVERIFY                # DATATWEAK(N, d) is this output's internal key
  OP_LESSTHANOREQUAL                                      # in <= out

withdraw_fee (100 B)  # witness: <sig>
  <H> OP_CHECKSIGVERIFY, then withdraw with <max_fee> OP_ADD OP_LESSTHANOREQUAL

recover  (45 B)   # no witness; keyless, in V and in U
  <PAIR> OP_TX <cold_spk> OP_EQUALVERIFY OP_LESSTHANOREQUAL

recover_fee (84 B)    # witness: <sig>; in V and in U
  <W> OP_CHECKSIGVERIFY <PAIR> OP_TX <cold_spk> OP_EQUALVERIFY <max_fee> OP_ADD OP_LESSTHANOREQUAL
```

- **Pairing.** Each input claims the output at its own index, and a partial trigger
  also claims index `i + input_count`. Both indexes are unique to the input, so no two
  inputs can share an unvault or a revault output. Fee inputs claim nothing, so their
  change can go in any slot that no vault input claims.
- **Fee rule.** A keyless path keeps the whole input amount at its paired output, and
  its fee comes from other inputs, as in CCV. Paying the fee from inside, up to
  `max_fee`, needs a key:
  - the hot key `H` for `trigger`, `partial` and `withdraw_fee`;
  - the watchtower key `W` for `recover_fee`.
- **Cooldown.** A vault output must be 6 blocks old before it can be triggered. A
  partial trigger's revault therefore cannot be triggered again before the watchtower
  recovers it.

### D. Rate-limited wallet (item 14)

The wallet is one UTXO whose internal key carries its state: `DATATWEAK(N, sha256(start) || spent)`,
where `start` is the height at which the current period began and `spent` is what has
been withdrawn since. Its tree is `{spend, {new_period, recover}}`. The fixed 32-byte
first field makes the state parse uniquely. Witness numbers must be byte-exact, so a
non-minimal encoding fails authentication.

- **`spend`** (189 B). The hot key signs, the state is authenticated, and the amount
  withdrawn is `input − paired successor`. The leaf requires `spent + withdrawn ≤ X`.
  The successor must be the same tree with the new state.
- **`new_period`** (214 B). `<P> OP_CSV OP_ROT OP_ROT` requires the input to be P blocks
  old and reuses P to require `start + P ≤ nLockTime < 500,000,000`.
  - The input age is what stops idle periods from piling up. nLockTime only bounds the
    current height from below, so without it a spender could chain new periods with
    past locktimes and spend them all at once.
  - CSV also makes the input non-final, so nLockTime is enforced.
  - The withdrawal must be at most X, and the new state is `(nLockTime, withdrawn)`.
- **`recover`** is `recover_fee`, keyed by the watchtower. A keyless recovery would let
  anyone freeze a spending wallet into cold storage.

At most X is spent per period, and at most 2X in any window of P blocks, per UTXO.
Measured costs: spend 876 WU, new period 936 WU, recover 627 WU; the most expensive uses
2.1M varops, 25.5% of its budget.

## Features and their required rejections

All cases are in [test/feature_gsr_vault.py](test/feature_gsr_vault.py), and every one
is checked against the node (`testmempoolaccept`). `results/table.md` gives each case
with the node's reject reason.

| Plan item | Construction | Rejected |
|---|---|---|
| Trigger, withdraw, recover | trigger → U(d) → withdraw after CSV 144, or recover | withdraw before the delay (`non-BIP68-final`); recovery elsewhere, from U and from V; trigger not signed by the hot key; trigger before the 6-block cooldown |
| Partial withdrawal, forced revault | `partial`: unvault + revault ≥ in − max_fee, revault at `i + n_in` | a further output draining the revault by max_fee + 1; remainder to another script; revault at the wrong index; a chained partial on the fresh revault (the watchtower's immediate recovery of it is accepted) |
| Withdrawal address at trigger | d in U's internal key (DATATWEAK) | withdraw to another address; a trigger whose unvault output carries another d |
| Fees inside trigger and recovery | max_fee bound, keyed; free fee inputs and change | fee of max_fee + 1 in trigger, `withdraw_fee` and `recover_fee` (exactly max_fee is accepted); fee from inside with the wrong key; a keyless withdraw or recovery taking 1 sat, or skimming max_fee to a third party's output |
| Batched triggers | CURRENT-index pairing | half-spend: 2 vault inputs, 1 output (OP_TX selects a missing output); 2 inputs whose second output is not the second unvault output. The output-0 negative control **accepts** the half-spend. |
| Rate-limited wallet | DATATWEAK state, locktime clock, input age | X + 1 in one spend; a second spend that brings the period total over X; a successor that resets the counter; a new period from an output younger than P; a new period with nLockTime < start + P, with a time-based locktime, or with a final sequence; a new period spending X + 1; after three idle periods, a chained second new period; a spend above X in the new period; recovery elsewhere or without the watchtower key |
| Ports | fixed template, indexed output | amount −1, change script, extra output and sequence mutations; one sat moved to change; covenant moved off its index; cold spend elsewhere |

## Security

An independent read-only review (the `gsr-reviewer` agent, against the gsr branch
source) found four issues in the first version. Each is now fixed or documented, and
covered by a test. A re-review of the fixes confirmed they close the holes and found
one further parameter issue, also fixed.

| Finding | Severity | Fix | Test |
|---|---|---|---|
| Chained partial triggers: the revault was immediately re-triggerable, so a hot-key thief could take max_fee per hop and drain the vault in about `A / max_fee` transactions | high | 6-block cooldown (CSV) on `trigger` and `partial`; `recover` has none | chained partial rejected; watchtower recovery of the fresh revault accepted |
| Rate-limit periods pile up: `new_period` could be chained with past locktimes, spending every idle period at once | medium-high | `new_period` requires the input to be P blocks old | after 3 idle periods, the second chained new period is rejected |
| Keyless `recover` and `withdraw` let anyone send max_fee to their own output, and anyone could force the rate-limited wallet to cold storage | low (bounded by max_fee) | keyless paths keep the whole amount; fee from inside needs H or W; wallet recovery needs W | skim to a third party rejected; 1-sat keyless fee rejected; wrong-key fee rejected |
| Rate limit is per UTXO, and deposits cannot merge (OP_SUB underflows when the successor exceeds the input) | low | documented | – |
| (re-review) A period or delay of 2^16 or more is cut to its low 16 bits by BIP 68, or turns time-based through bit 22, while the script still counts the full value | low | `csv_blocks()` asserts every CSV operand is 1..65,535 blocks | construction-time assertion |

What each party can still do:

- **Without a key:** nobody can take value. Anyone can push a vault or an unvault output
  to cold storage, paying the fee themselves, as with BIP 345's unauthenticated
  recovery.
- **Hot-key thief:** can take at most `max_fee` per vault UTXO, per cooldown that the
  watchtower misses, and triggers to the thief's d are recovered within the delay.
- **Watchtower-key thief:** can take at most `max_fee` per UTXO, and can only send
  funds to cold storage.
- **Rate-limited wallet:** at most 2X in any P blocks per UTXO.

## Where GSR needs `OP_FORWARDAMOUNT`

Consolidating several vault UTXOs into one successor output is the one plan item this
vault does not do. CURRENT-index pairing gives every vault input its own successor
output. That is what blocks the half-spend, and it is also what rules out fan-in. GSR
has no node-level amount aggregation, whereas CCV's default mode sums across inputs
(BIP 443).

**Why fan-in is hard.** Suppose several inputs each require "output j ≥ my amount".
One output j of the largest single amount then satisfies them all, and the rest goes to
fees: the half-spend. Safe fan-in needs each input to know which other inputs also
count on output j.

**What OP_TX can express today:**

- **Same-contract, bounded.** Each vault input sums the amounts of every input whose
  scriptPubKey equals its own, and requires `output j ≥ sum − max_fee`.
  - It stays safe when some of those inputs run other leaves: their value must then
    appear in two places, so the transaction is over-funded, never under-funded.
  - Sponsors can sit anywhere, because their scriptPubKey does not match.
  - There are no loops, so the sum is an unrolled scan to a bound B fixed in the
    address. My estimate, not measured: roughly 100–150 extra bytes per input with
    macros, and varops of order inputs × B. This is not built.
- **The study's `INPUT_TOTAL_AMOUNT` shortcut.** The leaf has constant size, but it
  allows exactly one sponsor, fixed at input 0.
- **A designated checker.** Input 0 checks the total, and the other inputs check only
  input 0's script. This is unsafe here: input 0 can run another leaf instead. A
  hot-key holder could spend input 0 through `trigger` while the other inputs' value
  went to fees.

**What needs `OP_FORWARDAMOUNT` (or CCV's deferred amount check):**

- fan-in across different contracts, such as two vaults with different keys, or a
  vault plus a pool exit, which cannot recognize each other;
- fan-in with no bound fixed at setup;
- doing it in O(1) per input.

`<output_index> OP_FORWARDAMOUNT` adds the current input's full amount to the minimum
that the selected output must carry. That gives the transaction a shared tally, the
only way an input can know its amount is not also being counted by someone else.

The aggregation study (`core/gsr/gsr-amount-aggregation-study`) has more numbers: a
symmetric check that grows as `n(48n + 350)` varops, 250 varops per input with
`OP_FORWARDAMOUNT`, and leaf sizes compared with CCV. They come from its older
Tapscript-v2 cost model and opcode bytes, and do not carry over to `gsr`. On ad6c16f a
single OP_TX already costs at least 2,470 varops. The prototype opcode also sits at
0xbf, which is OP_TX's byte on `gsr`.

## Method and caveats

- **Shapes.** The shapes match Wang's:
  - setup is one P2TR key-path input and one vault output;
  - the trigger adds a key-path fee input and a change output;
  - the hot and cold spends each add a fee input.

  Fee amounts do not change the weight, so the figures are deterministic. The CSV
  delay is 144 and `max_fee` is 100,000 sats; both are 1–3-byte pushes.
- **Unlike-for-like paths.**
  - The fixed-template and indexed-output hot paths are a CSV plus a hot-key signature
    to any address.
  - The GSR full withdrawal needs no signature, because d is fixed at trigger. Its cost
    goes into the trigger instead: the hot-key signature, d, and the tweaks.
  - In Wang's shapes the fee input pays every fee, so the keyless leaves are measured.
    The 1/1 rows use the keyed fee leaves.
- **Wang's figures.** Wang's CTV is P2WSH, with no control block. His shapes follow the
  Purrfect Vault. The comparison is per path, as in his Table 1.
- **Cooldown.** The cooldown is 6 blocks here. It must cover the watchtower's reaction
  time, and a new deposit waits that long before its first trigger.
- **Parallel UTXOs.** The rate limit applies per UTXO. Deposits that create more
  wallet UTXOs each get their own allowance.

## Files and running

```text
gsr_vault.py                 leaf scripts and Python twins of DATATWEAK/TAPTWEAK
test/feature_gsr_vault.py    regtest: activation, all four constructions, all must-reject cases, measurements
tools/varops_meter.cpp       exact per-input varops of a real transaction (links the gsr static libraries)
tools/build_meter.sh         builds it against gsr-stark-verifier/build/bitcoin
tools/report.py              results/measurements.json -> results/table.md
results/                     measurements.json, table.md
run.sh                       build the meter if needed, run the test, write the tables
```

```bash
./run.sh
```

`run.sh` expects the `gsr` build in `../gsr-stark-verifier/build/bitcoin`; to use
another, set `GSR_ROOT`. The deployment is activated on regtest with
`-vbparams=tapleaf_0xc2:0:3999999999`, mining until the status is `active`.

The two vaults are ported from `core/gsr/gsr-amount-aggregation-study` at
8f6a64b9b7, which is unmodified. The port changes three things:

- Selectors move to the version-0 layout:
  - the fixed template's `2f0302200203` becomes `005703222003`;
  - the indexed output's `000101040103` becomes `000000110403`.
- The leaf version is 0xC2, under the `tapleaf_0xc2` deployment instead of
  `script_restoration`.
- The indexed output's index-0 check is replaced by CURRENT pairing.
