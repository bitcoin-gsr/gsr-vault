## Full-path weight next to Wang 2026

Setup + trigger + hot (or cold) spend, in WU. Wang's shapes: setup 1/1, trigger 2/2, hot and cold 2/1; the last GSR row uses 1/1 for every step, paying fees from the vault and the unvault output.

| Construction | Hot | Cold | Note |
|---|---:|---:|---|
| **GSR full, fees from inside** | 1,704 | 1,729 | 1/1 shapes |
| CTV | 2,064 | 1,990 | Wang 2026 |
| TXHASH | 2,074 | 2,008 | Wang 2026 |
| **GSR fixed template** | 2,081 | 2,022 | Wang's TXHASH vault on 0xC2 |
| Presigned | 2,139 | 2,138 | Wang 2026 |
| APOAS | 2,139 | 2,138 | Wang 2026 |
| **GSR full** | 2,168 | 2,225 | all features |
| CCV | 2,186 | 2,177 | Wang 2026 |
| CAT (Purrfect) | 3,011 | 2,888 | Wang 2026 |

## Per-transaction measurements

Varops are exact, from the node's interpreter (`tools/varops_meter`). Budget is the transaction's BIP 440 budget: 10,000 × the weight of its participating inputs and shared data, less 500,000 per 0xC2 script-path input. Key-path fee inputs fund nothing.

Under a per-input budget of 10,000 × (50 + witness bytes), the tightest input uses 77.1% (GSR rate-limited wallet, spend).

| Construction | Step | Shape | WU | Varops | Budget | Share |
|---|---|---|---:|---:|---:|---:|
| GSR fixed template | trigger | 2/2 | 859 | 21,840 | 5,790,000 | 0.4% |
| GSR fixed template | hot | 2/1 | 778 | 508,982 | 4,980,000 | 10.2% |
| GSR fixed template | cold | 2/1 | 719 | 20,264 | 4,390,000 | 0.5% |
| any (P2TR key path) | setup | 1/1 | 444 | 0 | – | – |
| GSR full | trigger | 2/2 | 1,029 | 1,563,074 | 7,490,000 | 20.9% |
| GSR full | hot | 2/1 | 695 | 525,230 | 4,150,000 | 12.7% |
| GSR full | cold | 2/1 | 752 | 15,884 | 4,720,000 | 0.3% |
| GSR full (self-funded) | trigger | 1/1 | 627 | 1,563,074 | 5,770,000 | 27.1% |
| GSR full (self-funded) | hot | 1/1 | 633 | 1,035,292 | 5,830,000 | 17.8% |
| GSR full (self-funded) | cold | 1/1 | 658 | 525,946 | 6,080,000 | 8.7% |
| GSR full | vault recovery | 2/1 | 784 | 15,884 | 5,040,000 | 0.3% |
| GSR full | vault recovery, fee inside | 1/1 | 658 | 525,946 | 6,080,000 | 8.7% |
| GSR full (partial) | trigger | 2/3 | 1,248 | 1,582,070 | 9,680,000 | 16.3% |
| GSR full (partial) | trigger self-funded | 1/2 | 846 | 1,582,070 | 7,960,000 | 19.9% |
| GSR full (batch) | trigger | 3/3 | 1,614 | 3,126,148 | 12,840,000 | 24.3% |
| GSR rate-limited wallet | spend | 1/2 | 769 | 2,074,016 | 7,190,000 | 28.8% |
| GSR rate-limited wallet | new period | 1/2 | 796 | 1,562,039 | 7,460,000 | 20.9% |
| GSR rate-limited wallet | recover | 1/1 | 626 | 525,946 | 5,760,000 | 9.1% |
| GSR merge | recover keyless | 4/2 | 1,828 | 660,660 | 14,480,000 | 4.6% |
| GSR merge (single-coin leaf) | trigger | 1/1 | 659 | 1,563,074 | 6,090,000 | 25.7% |
| GSR merge (single-coin leaf) | recover | 1/1 | 690 | 525,946 | 6,400,000 | 8.2% |

## Merging n vault coins (bounded same-vault merge, bound 16)

Every step pays its fee from inside (1 output per merge, n per paired batch). "To a destination" is trigger + withdraw. Recovery uses the watchtower-key leaves. For n = 1 the merge vault uses its single-coin leaves, one tree level deeper than in the plain vault; the budget shares are those of the merge leaves.

| n | To a destination: merged | paired | saving | Recovery: merged | paired | saving | Merge trigger budget share | Merge recovery budget share |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 1,292 | 1,260 | -3% | 690 | 658 | -5% | 25.7% | 10.3% |
| 2 | 1,867 | 2,436 | 23% | 1,230 | 1,274 | 3% | 30.8% | 12.5% |
| 4 | 2,887 | 4,788 | 40% | 2,246 | 2,506 | 10% | 34.4% | 14.3% |
| 8 | 4,927 | 9,492 | 48% | 4,278 | 4,970 | 14% | 37.3% | 16.1% |
| 16 | 9,007 | 18,900 | 52% | 8,342 | 9,898 | 16% | 40.5% | 18.6% |

Per extra coin: merged trigger 510 WU, paired trigger 585 WU, paired withdraw 591 WU (merged withdraw stays 633 WU); merged recovery 508 WU, paired recovery 616 WU. Single-coin trigger from a merge vault: 659 WU (the extra leaves add one tree level).


## Must-reject cases (all rejected by the node unless marked)

| Case | Node result |
|---|---|
| fixed trigger: unvault amount -1 | Script evaluated without error but finished with a false/empty top stack element |
| fixed trigger: change to another script | Script evaluated without error but finished with a false/empty top stack element |
| fixed trigger: extra output | Script evaluated without error but finished with a false/empty top stack element |
| fixed trigger: fee input sequence changed | Script evaluated without error but finished with a false/empty top stack element |
| fixed trigger: version 1 | Script evaluated without error but finished with a false/empty top stack element |
| fixed trigger: locktime 1 | Script evaluated without error but finished with a false/empty top stack element |
| fixed trigger: vault input at index 1 | Script evaluated without error but finished with a false/empty top stack element |
| fixed hot spend: one block early | non-BIP68-final |
| fixed hot spend: one block early, nSequence lowered to match | Locktime requirement not satisfied |
| fixed hot spend: not signed by the hot key | Invalid Schnorr signature |
| fixed hot spend: empty signature | Script failed an OP_CHECKSIGVERIFY operation |
| fixed cold spend elsewhere | Script evaluated without error but finished with a false/empty top stack element |
| trigger: one block early | non-BIP68-final |
| trigger: one block early, nSequence lowered to match | Locktime requirement not satisfied |
| trigger: unvault output carries another destination than the witness | Script failed an OP_EQUALVERIFY operation |
| trigger: not signed by the hot key | Invalid Schnorr signature |
| trigger: empty signature | Script failed an OP_CHECKSIGVERIFY operation |
| withdraw: one block early | non-BIP68-final |
| withdraw: one block early, nSequence lowered to match | Locktime requirement not satisfied |
| withdraw to another address than the one fixed at trigger | Script failed an OP_EQUALVERIFY operation |
| keyless withdraw takes 1 sat from the unvault output | Script evaluated without error but finished with a false/empty top stack element |
| recovery elsewhere | Script failed an OP_EQUALVERIFY operation |
| keyless recovery takes 1 sat from the unvault output | Script evaluated without error but finished with a false/empty top stack element |
| trigger fee above max_fee | Script evaluated without error but finished with a false/empty top stack element |
| withdraw fee from inside: one block early | non-BIP68-final |
| withdraw fee from inside: one block early, nSequence lowered to match | Locktime requirement not satisfied |
| withdraw fee above max_fee | Script evaluated without error but finished with a false/empty top stack element |
| withdraw fee from inside without the hot key | Invalid Schnorr signature |
| withdraw fee from inside: empty signature | Script failed an OP_CHECKSIGVERIFY operation |
| withdraw fee from inside to another address than the one fixed at trigger | Script failed an OP_EQUALVERIFY operation |
| recovery fee above max_fee | Script evaluated without error but finished with a false/empty top stack element |
| recovery fee from inside without the watchtower key | Invalid Schnorr signature |
| recovery fee from inside: empty signature | Script failed an OP_CHECKSIGVERIFY operation |
| vault recovery elsewhere | Script failed an OP_EQUALVERIFY operation |
| partial: one block early | non-BIP68-final |
| partial: one block early, nSequence lowered to match | Locktime requirement not satisfied |
| partial: a fourth output drains the revault by max_fee + 1 | Script evaluated without error but finished with a false/empty top stack element |
| partial: remainder to another script | Script failed an OP_EQUALVERIFY operation |
| partial: revault not at index i + input count | Script failed an OP_EQUALVERIFY operation |
| partial: withdrawn part to another script than the unvault output | Script failed an OP_EQUALVERIFY operation |
| partial: empty signature | Script failed an OP_CHECKSIGVERIFY operation |
| chained partial trigger on a fresh revault (before the cooldown) | non-BIP68-final |
| half-spend: two vault inputs, one output (input 1 has no paired output) | OP_TX selection outside the transaction, or transaction context unavailable |
| trigger, two inputs: input 1's paired output pays someone else | Script failed an OP_EQUALVERIFY operation |
| trigger, two inputs: input 1's paired output holds 1,000 sats | Script evaluated without error but finished with a false/empty top stack element |
| trigger, two inputs: input 1 is larger than its paired output | Script evaluated without error but finished with a false/empty top stack element |
| partial, two inputs: input 1's unvault output pays someone else | Script failed an OP_EQUALVERIFY operation |
| partial, two inputs: input 1's unvault output holds 1,000 sats | Script evaluated without error but finished with a false/empty top stack element |
| partial, two inputs: input 1's revault output pays someone else | Script failed an OP_EQUALVERIFY operation |
| partial, two inputs: input 1's revault output holds 1,000 sats | Script evaluated without error but finished with a false/empty top stack element |
| partial, two inputs: input 1 is larger than its two outputs | Script evaluated without error but finished with a false/empty top stack element |
| recovery, two inputs: input 1's paired output pays someone else | Script failed an OP_EQUALVERIFY operation |
| recovery, two inputs: input 1's paired output holds 1,000 sats | Script evaluated without error but finished with a false/empty top stack element |
| recovery, two inputs: input 1 is larger than its paired output | Script evaluated without error but finished with a false/empty top stack element |
| recovery fee from inside, two inputs: input 1's paired output pays someone else | Script failed an OP_EQUALVERIFY operation |
| recovery fee from inside, two inputs: input 1's paired output holds 1,000 sats | Script evaluated without error but finished with a false/empty top stack element |
| recovery fee from inside, two inputs: input 1 is larger than its paired output | Script evaluated without error but finished with a false/empty top stack element |
| withdraw, two inputs: input 1's paired output pays someone else | Script failed an OP_EQUALVERIFY operation |
| withdraw, two inputs: input 1's paired output holds 1,000 sats | Script evaluated without error but finished with a false/empty top stack element |
| withdraw, two inputs: input 1 is larger than its paired output | Script evaluated without error but finished with a false/empty top stack element |
| withdraw fee from inside, two inputs: input 1's paired output pays someone else | Script failed an OP_EQUALVERIFY operation |
| withdraw fee from inside, two inputs: input 1's paired output holds 1,000 sats | Script evaluated without error but finished with a false/empty top stack element |
| withdraw fee from inside, two inputs: input 1 is larger than its paired output | Script evaluated without error but finished with a false/empty top stack element |
| negative control: half-spend against output-0 pairing | ACCEPTED, fee 0.10000000 BTC (half the funds) |
| wallet: one spend of X + 1 | OP_SUB or OP_1SUB result would be negative |
| wallet: successor does not count what is spent | Script evaluated without error but finished with a false/empty top stack element |
| wallet: spend to another script than the wallet's | Script evaluated without error but finished with a false/empty top stack element |
| wallet: empty signature | Script failed an OP_CHECKSIGVERIFY operation |
| wallet spend, two inputs: input 1's paired output pays someone else | Script evaluated without error but finished with a false/empty top stack element |
| wallet spend, two inputs: input 1's paired output holds 1,000 sats | OP_SUB or OP_1SUB result would be negative |
| wallet spend, two inputs: input 1 is larger than its paired output | OP_SUB or OP_1SUB result would be negative |
| wallet: second spend in the period exceeds X | OP_SUB or OP_1SUB result would be negative |
| wallet: spend claims nothing was spent before | Script failed an OP_EQUALVERIFY operation |
| wallet spend: adding coins raises what is left | OP_SUB or OP_1SUB result would be negative |
| wallet new period: one block early | non-BIP68-final |
| wallet new period: one block early, nSequence lowered to match | Locktime requirement not satisfied |
| wallet new_period: adding coins raises what is left | OP_SUB or OP_1SUB result would be negative |
| wallet new period, two inputs: input 1's paired output pays someone else | Script failed an OP_EQUALVERIFY operation |
| wallet new period, two inputs: input 1's paired output holds 1,000 sats | OP_SUB or OP_1SUB result would be negative |
| wallet new period, two inputs: input 1 is larger than its paired output | OP_SUB or OP_1SUB result would be negative |
| wallet: new period spends X + 1 | OP_SUB or OP_1SUB result would be negative |
| wallet: new period's successor does not count what is spent | Script failed an OP_EQUALVERIFY operation |
| wallet new period: empty signature | Script failed an OP_CHECKSIGVERIFY operation |
| wallet: chained new period spending a second idle period at once | non-BIP68-final |
| wallet: spend in the new period above X | OP_SUB or OP_1SUB result would be negative |
| wallet: recovery elsewhere | Script failed an OP_EQUALVERIFY operation |
| wallet: recovery without the watchtower key | Invalid Schnorr signature |
| merge trigger: one block early | non-BIP68-final |
| merge trigger: one block early, nSequence lowered to match | Locktime requirement not satisfied |
| merge trigger: output below the group total less max_fee | OP_SUB or OP_1SUB result would be negative |
| merge trigger: output carries another destination than the witness | Script failed an OP_EQUALVERIFY operation |
| merge trigger: not signed by the hot key | Invalid Schnorr signature |
| merge trigger: two extra witness items (a fake input record) | Script failed an OP_EQUALVERIFY operation |
| merge trigger: empty signature | Script failed an OP_CHECKSIGVERIFY operation |
| merge trigger: anchor m at the fee input, not a group member | Script failed an OP_EQUALVERIFY operation |
| merge trigger: a relayer pads m with a zero byte (same txid, heavier) | Script failed an OP_EQUALVERIFY operation |
| merge trigger: members carry different destinations | Script failed an OP_EQUALVERIFY operation |
| merge trigger: anchor runs the single-coin trigger, output below the total less max_fee | OP_SUB or OP_1SUB result would be negative |
| merge trigger: anchor m beyond the last input | OP_TX selection outside the transaction, or transaction context unavailable |
| merge recovery (keyless): 1 sat short of the group total | OP_SUB or OP_1SUB result would be negative |
| merge recovery: member 0 recovers alone into output 0, the merge cannot count it twice | OP_SUB or OP_1SUB result would be negative |
| merge recovery fee from inside without the watchtower key | Invalid Schnorr signature |
| merge recovery (keyless) to another script than the recovery address | Script failed an OP_EQUALVERIFY operation |
| merge recovery: each member anchors its own output holding one coin | OP_SUB or OP_1SUB result would be negative |
| merge recovery (keyless): two extra witness items (a fake input record) | Script failed an OP_EQUALVERIFY operation |
| merge recovery (keyless): a relayer pads m with a zero byte | Script failed an OP_EQUALVERIFY operation |
| merge recovery (watchtower) to another script than the recovery address | Script failed an OP_EQUALVERIFY operation |
| merge recovery fee above max_fee | OP_SUB or OP_1SUB result would be negative |
| merge recovery (watchtower): a relayer pads m with a zero byte | Script failed an OP_EQUALVERIFY operation |
| merge recovery (watchtower): anchor m at the fee input, not a group member | Script failed an OP_EQUALVERIFY operation |
| merge recovery (watchtower): two extra witness items (a fake input record) | Script failed an OP_EQUALVERIFY operation |
| merge recovery (watchtower): empty signature | Script failed an OP_CHECKSIGVERIFY operation |
| merge output on another vault's paired output (anchor not a member) | Script failed an OP_EQUALVERIFY operation |
| two vaults with the same recovery address merge into one output | Script failed an OP_EQUALVERIFY operation |
| negative control: unanchored merge claims another vault's paired output | ACCEPTED, fee 0.10002000 BTC (the other vault's whole coin) |
| merge with 17 inputs, above the bound 16 | Stack size must be exactly one after execution |
