"""GSR (Tapleaf 0xC2) vault scripts for jmoik/bitcoin `gsr` @ ad6c16f.

Four constructions:

* FixedTemplateVault -- every covenant step is a template: the leaf hashes an
  OP_TX selection (version, locktime, counts, sequences, outputs, input index,
  annex) and compares it with a constant. The same construction as Wang's TXHASH
  vault, used to calibrate against his numbers.
* GsrVault -- the full vault: hot-key trigger, withdrawal destination carried in
  the unvault output's internal key (DATATWEAK), CSV withdrawal, recovery from
  the vault and from the unvault output, fees from inside bounded by max_fee,
  partial withdrawal with a forced revault, and CURRENT-index pairing so batched
  triggers cannot be half-spent.
* MergeVault -- GsrVault plus leaves that spend up to `bound` coins of the vault
  into one output (trigger or recovery): each input sums the inputs that share its
  scriptPubKey, anchored at a member's index.
* RateLimitedWallet -- at most X sats per period, state (period start, spent)
  carried in the internal key with DATATWEAK; recovery leaf as in GsrVault.

Every leaf is Tapleaf 0xC2. Numbers are BIP 441 unsigned little-endian.
"""

import hashlib

from test_framework.key import tweak_add_pubkey
from test_framework.script import (
    CScript,
    LEAF_VERSION_0XC2,
    OP_0,
    OP_ADD,
    OP_CALLMACRO,
    OP_CAT,
    OP_CHECKSEQUENCEVERIFY,
    OP_CHECKSIG,
    OP_CHECKSIGVERIFY,
    OP_DEPTH,
    OP_DROP,
    OP_DUP,
    OP_ENDIF,
    OP_EQUAL,
    OP_EQUALVERIFY,
    OP_FROMALTSTACK,
    OP_GREATERTHAN,
    OP_GREATERTHANOREQUAL,
    OP_IF,
    OP_LESSTHAN,
    OP_LESSTHANOREQUAL,
    OP_MACRO,
    OP_MUL,
    OP_OVER,
    OP_PICK,
    OP_ROLL,
    OP_ROT,
    OP_SHA256,
    OP_SUB,
    OP_SWAP,
    OP_TOALTSTACK,
    OP_TUCK,
    OP_TWEAKADD,
    OP_TX,
    OP_VERIFY,
    OP_2DUP,
    taproot_construct,
)

# BIP 341 NUMS point: no key path, and the fixed key N of DATATWEAK.
NUMS = bytes.fromhex("50929b74c1a04954b78b4b6035e97a5e078a5a0f28ec96d547bfee9ace803ac0")
P2TR_PREFIX = b"\x51\x20"

# --- OP_TX selectors (version 0, six bytes) --------------------------------------
COLLATE, TX_VERSION, TX_LOCKTIME, INPUT_TOTAL_COUNT, OUTPUT_TOTAL_COUNT = 0x01, 0x02, 0x04, 0x10, 0x40
CURRENT_INPUT_INDEX, CURRENT_TAPROOT_ANNEX, CURRENT_INTERNAL_KEY, CURRENT_TAPTREE_ROOT = 0x01, 0x02, 0x20, 0x40
NONE, CURRENT, ALL, SINGLE = 0, 1, 2, 3
IN_AMOUNT, IN_SPK, IN_SEQUENCE = 0x04, 0x08, 0x20
OUT_AMOUNT, OUT_SPK = 0x01, 0x02


def selector(globals_=0, context=0, inputs=NONE, outputs=NONE, in_fields=0, out_fields=0):
    return bytes([0, globals_, context, (inputs << 4) | outputs, in_fields, out_fields])


# [in_amount out_amount out_spk] of the current input and the output at its index.
SEL_PAIR = selector(inputs=CURRENT, outputs=CURRENT, in_fields=IN_AMOUNT, out_fields=OUT_AMOUNT | OUT_SPK)
# [in_amount out_amount]
SEL_PAIR_AMOUNTS = selector(inputs=CURRENT, outputs=CURRENT, in_fields=IN_AMOUNT, out_fields=OUT_AMOUNT)
# [out_spk] at the current index
SEL_PAIR_SPK = selector(outputs=CURRENT, out_fields=OUT_SPK)
# [input_count current_index]
SEL_NIN_INDEX = selector(globals_=INPUT_TOTAL_COUNT, context=CURRENT_INPUT_INDEX)
# <j> -> [out_amount out_spk] of output j
SEL_OUT_SINGLE = selector(outputs=SINGLE, out_fields=OUT_AMOUNT | OUT_SPK)
# [spk] of the current input's prevout
SEL_IN_SPK = selector(inputs=CURRENT, in_fields=IN_SPK)
SEL_INTERNAL_KEY = selector(context=CURRENT_INTERNAL_KEY)
SEL_TAPTREE_ROOT = selector(context=CURRENT_TAPTREE_ROOT)
SEL_LOCKTIME = selector(globals_=TX_LOCKTIME)
# TemplateHash-like: 00 57 03 22 20 03.
SEL_TEMPLATE = selector(
    globals_=COLLATE | TX_VERSION | TX_LOCKTIME | INPUT_TOTAL_COUNT | OUTPUT_TOTAL_COUNT,
    context=CURRENT_INPUT_INDEX | CURRENT_TAPROOT_ANNEX,
    inputs=ALL, outputs=ALL, in_fields=IN_SEQUENCE, out_fields=OUT_AMOUNT | OUT_SPK,
)
# <m> -> [spk] of input m
SEL_IN_SINGLE_SPK = selector(inputs=SINGLE, in_fields=IN_SPK)
# [a0 s0 a1 s1 ...]: amount and scriptPubKey of every input
SEL_IN_ALL_AMOUNT_SPK = selector(inputs=ALL, in_fields=IN_AMOUNT | IN_SPK)
# The pre-fix pairing used by the half-spend negative control: current input, output 0.
SEL_IN_CUR_OUT_SINGLE = selector(inputs=CURRENT, outputs=SINGLE, in_fields=IN_AMOUNT, out_fields=OUT_AMOUNT | OUT_SPK)
assert SEL_TEMPLATE.hex() == "005703222003"
assert SEL_PAIR.hex() == "000000110403"


def num(n):
    """A script push of n as a BIP 441 number (OP_0..OP_16 or minimal unsigned LE bytes)."""
    assert n >= 0
    if n <= 16:
        return n
    b = n.to_bytes((n.bit_length() + 7) // 8, "little")
    assert b != b"\x81", "0x81 has no minimal push in 0xC2"
    return b


def num_bytes(n):
    """The stack element OP_TX or arithmetic produces for n."""
    return n.to_bytes((n.bit_length() + 7) // 8, "little") if n else b""


def csv_blocks(n):
    """A CSV operand that means exactly n blocks.

    BIP 68 reads only the low 16 bits and bit 22 (time-based), and skips the
    check when bit 31 is set, so a larger value would enforce a different delay
    than the block count the script also uses.
    """
    assert 0 < n < 1 << 16, "relative block delays must be 1..65535"
    return num(n)


def sha256(b):
    return hashlib.sha256(b).digest()


# --- Fragments ------------------------------------------------------------------
def TAG(tag):
    return [tag.encode(), OP_SHA256, OP_DUP, OP_CAT]


# [P r] -> [Q]: BIP 341 output key of internal key P and tree root r.
TAPTWEAK = [OP_OVER, OP_SWAP, OP_CAT, *TAG("TapTweak"), OP_SWAP, OP_CAT, OP_SHA256, OP_SWAP, OP_TWEAKADD]
# [N d] -> [K]: K = N + sha256(N || d)·G.
DATATWEAK = [OP_OVER, OP_SWAP, OP_CAT, OP_SHA256, OP_SWAP, OP_TWEAKADD]


def max_fee_check(max_fee):
    """[in out] -> [in <= out + max_fee]."""
    return [num(max_fee), OP_ADD, OP_LESSTHANOREQUAL]


def datatweak(key, data):
    """Python twin of DATATWEAK (x-only, even-y lift as OP_TWEAKADD)."""
    out, _neg = tweak_add_pubkey(key, sha256(key + data))
    return out


def p2tr(xonly):
    return taproot_construct(xonly).scriptPubKey


def control_block(tap, leaf):
    info = tap.leaves[leaf]
    return bytes([info.version | tap.negflag]) + tap.internal_pubkey + info.merklebranch


def leaf_witness(tap, leaf, args=()):
    return [*args, bytes(tap.leaves[leaf].script), control_block(tap, leaf)]


# --- 1. Fixed template ---------------------------------------------------------
def template_hash(version, locktime, sequences, outputs, input_index=0, annex=b""):
    """SHA256 of the SEL_TEMPLATE collation."""
    pre = version.to_bytes(4, "little") + locktime.to_bytes(4, "little")
    pre += len(sequences).to_bytes(4, "little") + b"".join(s.to_bytes(4, "little") for s in sequences)
    pre += len(outputs).to_bytes(4, "little") + b"".join(o.serialize() for o in outputs)
    pre += input_index.to_bytes(4, "little")
    pre += bytes([len(annex)]) + annex
    return sha256(pre)


def template_leaf(h):
    return CScript([SEL_TEMPLATE, OP_TX, OP_SHA256, h, OP_EQUAL])


def hot_key_leaf(delay, hot):
    return CScript([csv_blocks(delay), OP_CHECKSEQUENCEVERIFY, OP_DROP, hot, OP_CHECKSIG])


class FixedTemplateVault:
    """Vault -> unvault -> {hot after delay, cold}, every covenant step a template.

    Wang's shapes: the trigger has 2 inputs (vault, fee) and 2 outputs (unvault,
    change with a fixed amount and script); the cold spend 2 inputs and 1 output.
    Only the fee input's outpoint and amount are free.
    """

    def __init__(self, *, hot, cold_spk, change_spk, vault_amount, change_amount, delay, seq=0xFFFFFFFD):
        from test_framework.messages import CTxOut
        self.cold_out = CTxOut(vault_amount, cold_spk)
        self.hot_leaf = hot_key_leaf(delay, hot)
        self.cold_leaf = template_leaf(template_hash(2, 0, [seq, seq], [self.cold_out]))
        self.unvault_tap = taproot_construct(NUMS, [
            ("hot", self.hot_leaf, LEAF_VERSION_0XC2),
            ("cold", self.cold_leaf, LEAF_VERSION_0XC2),
        ])
        self.trigger_outputs = [CTxOut(vault_amount, self.unvault_tap.scriptPubKey), CTxOut(change_amount, change_spk)]
        self.seq = seq
        self.vault_leaf = template_leaf(template_hash(2, 0, [seq, seq], self.trigger_outputs))
        self.vault_tap = taproot_construct(NUMS, [("vault", self.vault_leaf, LEAF_VERSION_0XC2)])


# --- 2. Full GSR vault ---------------------------------------------------------------
# Fee rule: a path that anyone may take (recover, withdraw) keeps the whole input
# amount at its paired output, so its fee comes from other inputs. Paying the fee
# from inside, up to max_fee, needs a key: the hot key for trigger, partial and
# withdraw_fee, the watchtower key for recover_fee. Otherwise anyone could take
# max_fee from every vault UTXO through a keyless leaf.
def recover_leaf(cold_spk):
    """# witness: (none). The paired output pays cold_spk the whole input."""
    return CScript([SEL_PAIR, OP_TX, cold_spk, OP_EQUALVERIFY, OP_LESSTHANOREQUAL])


def recover_fee_leaf(cold_spk, watch, max_fee):
    """# witness: <sig>. The watchtower key pays up to max_fee from inside."""
    return CScript([watch, OP_CHECKSIGVERIFY, SEL_PAIR, OP_TX, cold_spk, OP_EQUALVERIFY, *max_fee_check(max_fee)])


def _withdraw_body(delay):
    # [] -> [in out]: after the delay the paired output pays d, read from that
    # output: DATATWEAK(N, its scriptPubKey) must be this output's internal key.
    return [
        csv_blocks(delay), OP_CHECKSEQUENCEVERIFY, OP_DROP,
        SEL_PAIR, OP_TX,                             # [in out d]
        NUMS, OP_TUCK, *DATATWEAK[1:],               # [in out K]
        SEL_INTERNAL_KEY, OP_TX, OP_EQUALVERIFY,     # [in out]
    ]


def withdraw_leaf(delay):
    """# witness: (none). Pay d the whole input after the delay."""
    return CScript([*_withdraw_body(delay), OP_LESSTHANOREQUAL])


def withdraw_fee_leaf(delay, hot, max_fee):
    """# witness: <sig>. As withdraw; the hot key pays up to max_fee from inside."""
    return CScript([hot, OP_CHECKSIGVERIFY, *_withdraw_body(delay), *max_fee_check(max_fee)])


def unvault_spk_fragment(unvault_root):
    """[d] -> [spk of the unvault output carrying d].

    N is the vault's own internal key (NUMS), read with OP_TX rather than pushed;
    `<r> TAPTWEAK` is written `DUP <r> CAT ...` for the constant root.
    """
    return [
        SEL_INTERNAL_KEY, OP_TX, OP_TUCK, *DATATWEAK[1:],               # [K]   DATATWEAK(N, d)
        OP_DUP, unvault_root, OP_CAT, *TAPTWEAK[3:],                     # [Q]   TAPTWEAK(K, r_U)
        P2TR_PREFIX, OP_SWAP, OP_CAT,
    ]


def _cooldown(blocks):
    # A vault UTXO must be `blocks` old before a trigger, so a revault from a
    # partial trigger cannot be triggered again before the watchtower recovers it.
    return [csv_blocks(blocks), OP_CHECKSEQUENCEVERIFY, OP_DROP]


def trigger_leaf(hot, unvault_root, max_fee, cooldown, out_selector=SEL_PAIR, out_operand=None):
    """# witness: <d> <sig>. The paired output is the unvault output for d."""
    operand = [] if out_operand is None else [out_operand]
    return CScript([
        hot, OP_CHECKSIGVERIFY, *_cooldown(cooldown),   # [d]
        *unvault_spk_fragment(unvault_root),         # [spkU]
        *operand, out_selector, OP_TX,               # [spkU in out spk]
        3, OP_ROLL, OP_EQUALVERIFY,                  # [in out]
        *max_fee_check(max_fee),
    ])


def partial_trigger_leaf(hot, unvault_root, max_fee, cooldown):
    """# witness: <d> <sig>. Output i unvaults, output i + input_count revaults.

    unvault + revault >= input - max_fee, and the revault output has this
    input's own scriptPubKey. Index i + n is unique to input i, so no two inputs
    can claim one revault output. The revault waits out the cooldown again.
    """
    return CScript([
        hot, OP_CHECKSIGVERIFY, *_cooldown(cooldown),   # [d]
        *unvault_spk_fragment(unvault_root),         # [spkU]
        SEL_PAIR, OP_TX,                             # [spkU in u u_spk]
        3, OP_ROLL, OP_EQUALVERIFY,                  # [in u]
        SEL_NIN_INDEX, OP_TX, OP_ADD,                # [in u j]
        SEL_OUT_SINGLE, OP_TX,                       # [in u r r_spk]
        SEL_IN_SPK, OP_TX, OP_EQUALVERIFY,           # [in u r]
        OP_ADD, *max_fee_check(max_fee),
    ])


class GsrVault:
    def __init__(self, *, hot, watch, cold_spk, delay, max_fee, cooldown):
        self.hot, self.cold_spk, self.max_fee, self.cooldown = hot, cold_spk, max_fee, cooldown
        self.withdraw_leaf = withdraw_leaf(delay)
        self.withdraw_fee_leaf = withdraw_fee_leaf(delay, hot, max_fee)
        self.recover_leaf = recover_leaf(cold_spk)
        self.recover_fee_leaf = recover_fee_leaf(cold_spk, watch, max_fee)
        # The unvault tree is fixed; d lives in its internal key.
        self.unvault_tree = [
            ("withdraw", self.withdraw_leaf, LEAF_VERSION_0XC2),
            [("recover", self.recover_leaf, LEAF_VERSION_0XC2),
             [("withdraw_fee", self.withdraw_fee_leaf, LEAF_VERSION_0XC2),
              ("recover_fee", self.recover_fee_leaf, LEAF_VERSION_0XC2)]],
        ]
        self.unvault_root = taproot_construct(NUMS, self.unvault_tree).merkle_root
        self.trigger_leaf = trigger_leaf(hot, self.unvault_root, max_fee, cooldown)
        self.partial_leaf = partial_trigger_leaf(hot, self.unvault_root, max_fee, cooldown)
        self.vault_tap = taproot_construct(NUMS, [
            ("trigger", self.trigger_leaf, LEAF_VERSION_0XC2),
            [("partial", self.partial_leaf, LEAF_VERSION_0XC2),
             [("recover", self.recover_leaf, LEAF_VERSION_0XC2),
              ("recover_fee", self.recover_fee_leaf, LEAF_VERSION_0XC2)]],
        ])

    def unvault_tap(self, d):
        return taproot_construct(datatweak(NUMS, d), self.unvault_tree)


class WeakPairingVault(GsrVault):
    """Negative control: the trigger checks output 0 (SINGLE) instead of the
    output at the current index, so two inputs can share one unvault output."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.trigger_leaf = trigger_leaf(self.hot, self.unvault_root, self.max_fee, self.cooldown,
                                         out_selector=SEL_IN_CUR_OUT_SINGLE, out_operand=0)
        self.vault_tap = taproot_construct(NUMS, [("trigger", self.trigger_leaf, LEAF_VERSION_0XC2)])


# --- 3. Bounded same-vault merge ----------------------------------------------------
# Several coins of one vault spend into ONE output. Every coin of a vault has the
# same scriptPubKey, so each merging input can find its siblings itself: it sums the
# amounts of all inputs with its own scriptPubKey and requires the merge output to
# hold that sum. Each input's check alone keeps the whole group's value in that
# output, whatever leaves the other inputs run.
#
# The merge output sits at index m, and input m must itself be a group member (the
# anchor). That keeps every output claimed by at most one contract: a coin of
# another contract pairs only with the output at its own index, which is never a
# member's index, and two groups never share an anchor. Without the anchor a merge
# could claim another coin's paired output and let that coin's value go to fees
# (WeakMergeVault, the negative control).
#
# Script has no loops, so the scan is `bound` guarded copies of one step, stored
# once as a macro. The witness item count is pinned with OP_DEPTH, so the guard
# knows exactly how many stack items are input records, and after the scan none
# may be left: a transaction with more than `bound` inputs fails.

def _compact_size(n):
    assert n < 253
    return bytes([n])


def repeat_macro(step_ops, count):
    """(declarations, references): the references unroll to `count` copies of step_ops.

    Body 0 is the step, body k the step 2^k times (two references to body k-1),
    and the main script references the bodies of count's set bits.
    """
    assert count >= 1
    bodies = [bytes(CScript(step_ops))]
    while 1 << len(bodies) <= count:
        k = len(bodies) - 1
        bodies.append(bytes([OP_CALLMACRO, k, OP_CALLMACRO, k]))
    decls = b"".join(bytes([OP_MACRO]) + _compact_size(len(b)) + b for b in bodies)
    refs = b"".join(bytes([OP_CALLMACRO, k]) for k in range(len(bodies)) if count >> k & 1)
    return decls, refs


def assemble(decls, *parts):
    """A committed script: macro declarations, then the main script from op lists and raw references."""
    return CScript(decls + b"".join(p if isinstance(p, bytes) else bytes(CScript(p)) for p in parts))


# [.. a s acc] -> [.. acc + a·(s == my)] while input records remain above [o_amt],
# with `my` (this input's scriptPubKey) on the altstack.
MERGE_STEP = [
    OP_DEPTH, 2, OP_GREATERTHAN, OP_IF,
    OP_SWAP, OP_FROMALTSTACK, OP_DUP, OP_TOALTSTACK, OP_EQUAL,   # [a acc eq]
    OP_ROT, OP_MUL, OP_ADD,                                      # [acc']
    OP_ENDIF,
]


def _pin_witness(count):
    return [OP_DEPTH, count, OP_EQUALVERIFY]


def merge_sum(bound, anchor=True):
    """(declarations, pre, refs, post): [m T] -> [o_amt sum].

    Output m pays T; with `anchor`, input m has this input's scriptPubKey; sum is the
    total of all inputs with this input's scriptPubKey; at most `bound` inputs.
    """
    decls, refs = repeat_macro(MERGE_STEP, bound)
    # OP_TX reads m as a number and accepts trailing zero bytes, and signatures do not
    # commit to the witness, so a relayer could pad m and inflate the weight. m + 0 is
    # minimal, so requiring m == m + 0 fixes its encoding.
    pre = [OP_OVER, OP_DUP, OP_0, OP_ADD, OP_EQUALVERIFY]                   # [m T]
    pre += [SEL_IN_SPK, OP_TX, OP_DUP, OP_TOALTSTACK]                      # [m T my]
    pre += [2, OP_PICK, SEL_IN_SINGLE_SPK, OP_TX, OP_EQUALVERIFY] if anchor else [OP_DROP]  # [m T]
    pre += [
        OP_SWAP, SEL_OUT_SINGLE, OP_TX,                                     # [T o_amt o_spk]
        OP_ROT, OP_EQUALVERIFY,                                             # [o_amt]
        SEL_IN_ALL_AMOUNT_SPK, OP_TX, OP_0,                                 # [o_amt a0 s0 .. acc]
    ]
    post = [OP_DEPTH, 2, OP_EQUALVERIFY]                                    # [o_amt sum]
    return decls, pre, refs, post


def merge_trigger_leaf(hot, unvault_root, max_fee, cooldown, bound, anchor=True):
    """# witness: <m> <d> <sig>. Output m is the unvault output for d and holds the
    group's total less at most max_fee."""
    decls, pre, refs, post = merge_sum(bound, anchor)
    head = [*_pin_witness(3), hot, OP_CHECKSIGVERIFY, *_cooldown(cooldown),  # [m d]
            *unvault_spk_fragment(unvault_root)]                            # [m spkU]
    return assemble(decls, head + pre, refs, post + [OP_SWAP, *max_fee_check(max_fee)])


def merge_recover_leaf(cold_spk, bound, anchor=True):
    """# witness: <m>. Output m pays cold_spk the group's whole total."""
    decls, pre, refs, post = merge_sum(bound, anchor)
    return assemble(decls, [*_pin_witness(1), cold_spk] + pre, refs, post + [OP_GREATERTHANOREQUAL])


def merge_recover_fee_leaf(cold_spk, watch, max_fee, bound):
    """# witness: <m> <sig>. As merge_recover; the watchtower key pays up to max_fee from inside."""
    decls, pre, refs, post = merge_sum(bound)
    head = [*_pin_witness(2), watch, OP_CHECKSIGVERIFY, cold_spk]
    return assemble(decls, head + pre, refs, post + [OP_SWAP, *max_fee_check(max_fee)])


class MergeVault(GsrVault):
    """GsrVault plus three merge leaves; the single-coin leaves sit one level deeper."""

    def __init__(self, *, bound=16, anchor=True, **kw):
        super().__init__(**kw)
        self.merge_trigger_leaf = merge_trigger_leaf(self.hot, self.unvault_root, self.max_fee, self.cooldown, bound, anchor)
        self.merge_recover_leaf = merge_recover_leaf(self.cold_spk, bound, anchor)
        self.merge_recover_fee_leaf = merge_recover_fee_leaf(self.cold_spk, kw["watch"], self.max_fee, bound)
        self.vault_tap = taproot_construct(NUMS, [
            [("trigger", self.trigger_leaf, LEAF_VERSION_0XC2),
             [("partial", self.partial_leaf, LEAF_VERSION_0XC2),
              [("recover", self.recover_leaf, LEAF_VERSION_0XC2),
               ("recover_fee", self.recover_fee_leaf, LEAF_VERSION_0XC2)]]],
            [("merge_trigger", self.merge_trigger_leaf, LEAF_VERSION_0XC2),
             [("merge_recover", self.merge_recover_leaf, LEAF_VERSION_0XC2),
              ("merge_recover_fee", self.merge_recover_fee_leaf, LEAF_VERSION_0XC2)]],
        ])


class WeakMergeVault(MergeVault):
    """Negative control: the merge leaves without the anchor check."""

    def __init__(self, **kw):
        super().__init__(anchor=False, **kw)


# --- 4. Rate-limited wallet ----------------------------------------------------------
def state_data(start, spent):
    """d = sha256(start) || spent. The fixed-size first part makes d parse uniquely."""
    return sha256(num_bytes(start)) + num_bytes(spent)


ENCODE_STATE = [OP_SWAP, OP_SHA256, OP_SWAP, OP_CAT]   # [start spent] -> [d]
LOCKTIME_THRESHOLD = 500_000_000


def _authenticate_state():
    # [start spent] -> [start spent], failing unless DATATWEAK(N, d) is the internal key.
    return [OP_2DUP, *ENCODE_STATE, NUMS, OP_TUCK, *DATATWEAK[1:], SEL_INTERNAL_KEY, OP_TX, OP_EQUALVERIFY]


def _successor_check():
    # [start' spent'] -> [], the paired output is this contract with the new state.
    return [*ENCODE_STATE, NUMS, OP_TUCK, *DATATWEAK[1:], SEL_TAPTREE_ROOT, OP_TX, *TAPTWEAK,
            P2TR_PREFIX, OP_SWAP, OP_CAT, SEL_PAIR_SPK, OP_TX, OP_EQUALVERIFY]


def rl_spend_leaf(hot, limit):
    """# witness: <sig> <start> <spent>. Same period: spent + withdrawn <= limit."""
    return CScript([
        *_authenticate_state(),                          # [sig start spent]
        SEL_PAIR_AMOUNTS, OP_TX, OP_SUB,                 # [sig start spent a]   a = in - successor
        OP_ADD,                                          # [sig start spent']
        OP_DUP, num(limit), OP_LESSTHANOREQUAL, OP_VERIFY,
        *_successor_check(),                             # [sig]
        hot, OP_CHECKSIG,
    ])


def rl_new_period_leaf(hot, limit, period):
    """# witness: <sig> <start> <spent>. start + period <= nLockTime starts a new
    period at nLockTime with withdrawn <= limit.

    The input must also be `period` blocks old (CSV). nLockTime only bounds the
    current height from below, so without the age a spender could chain new
    periods with past locktimes and spend every idle period at once. CSV also
    makes the input non-final, so nLockTime is enforced.
    """
    return CScript([
        csv_blocks(period), OP_CHECKSEQUENCEVERIFY,      # [sig start spent P]   P is also the period length
        OP_ROT, OP_ROT,                                  # [sig P start spent]
        *_authenticate_state(),
        OP_DROP, OP_ADD,                                 # [sig end]
        SEL_LOCKTIME, OP_TX,                             # [sig end lt]
        OP_DUP, num(LOCKTIME_THRESHOLD), OP_LESSTHAN, OP_VERIFY,   # heights only
        OP_TUCK, OP_LESSTHANOREQUAL, OP_VERIFY,          # [sig lt]
        SEL_PAIR_AMOUNTS, OP_TX, OP_SUB,                 # [sig lt a]
        OP_DUP, num(limit), OP_LESSTHANOREQUAL, OP_VERIFY,
        *_successor_check(),                             # [sig]
        hot, OP_CHECKSIG,
    ])


class RateLimitedWallet:
    def __init__(self, *, hot, watch, cold_spk, limit, period, max_fee):
        self.period = period
        self.spend_leaf = rl_spend_leaf(hot, limit)
        self.new_period_leaf = rl_new_period_leaf(hot, limit, period)
        # A spending wallet that anyone could push to cold storage would be a
        # denial of service, so its recovery needs the watchtower key.
        self.recover_leaf = recover_fee_leaf(cold_spk, watch, max_fee)
        self.tree = [
            ("spend", self.spend_leaf, LEAF_VERSION_0XC2),
            [("new_period", self.new_period_leaf, LEAF_VERSION_0XC2), ("recover", self.recover_leaf, LEAF_VERSION_0XC2)],
        ]

    def tap(self, start, spent):
        return taproot_construct(datatweak(NUMS, state_data(start, spent)), self.tree)
