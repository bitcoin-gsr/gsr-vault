"""GSR (Tapleaf 0xC2) vaults for jmoik/bitcoin `gsr` @ ad6c16f. The leaves are in vault.gsr.

* FixedTemplateVault -- every covenant step is a template (a hash of an OP_TX selection). The
  same construction as Wang's TXHASH vault, used to calibrate against the report's numbers.
* GsrVault -- the full vault: hot-key trigger, withdrawal destination carried in the unvault
  output's internal key, CSV withdrawal, recovery from the vault and from the unvault output,
  fees from inside bounded by max_fee, partial withdrawal with a forced revault, and
  CURRENT-index pairing so batched triggers cannot be half-spent.
* MergeVault -- GsrVault plus leaves that spend up to `bound` coins of the vault into one output.
* RateLimitedWallet -- at most X sats per period; what is left of it is in the internal key.

Fee rule: a path that anyone may take (recover, withdraw) keeps the whole input amount at its
paired output, so its fee comes from other inputs. Paying the fee from inside, up to max_fee,
needs a key: the hot key for trigger, partial and withdraw_fee, the watchtower key for
recover_fee. Otherwise anyone could take max_fee from every vault UTXO through a keyless leaf.

A merge output sits at index m, and input m must itself be a group member (the anchor). That
keeps every output claimed by at most one contract: a coin of another contract pairs only with
the output at its own index (partial also with i + input_count, which is no input's index),
never with a member's, and two groups never share an anchor. Every member sums all inputs at its own scriptPubKey, so each check alone keeps the
whole group's value in that output.
"""
import hashlib
import struct

from test_framework.key import tweak_add_pubkey
from test_framework.messages import CTxOut
from test_framework.script import LEAF_VERSION_0XC2, taproot_construct

from gsrc import leaf


def sha256(b):
    return hashlib.sha256(b).digest()


# N: the fixed key of the data tweak, and the internal key of the template vault's outputs. The
# x-coordinate is a hash, so nobody knows its discrete logarithm.
NUMS = sha256(b"")


def num_bytes(n):
    """The stack element OP_TX or arithmetic produces for n."""
    return n.to_bytes((n.bit_length() + 7) // 8, "little") if n else b""


def datatweak(d):
    """N + sha256(d)·G, as the function in vault.gsr computes it."""
    return tweak_add_pubkey(NUMS, sha256(d))[0]


def p2tr(xonly):
    return taproot_construct(xonly).scriptPubKey


def tree(**scripts):
    """The scripts as [first, [second, [third, ...]]]: each one level below the previous."""
    *rest, node = [(name, script, LEAF_VERSION_0XC2) for name, script in scripts.items()]
    for item in reversed(rest):
        node = [item, node]
    return node if rest else [node]


def leaf_witness(tap, name, args=()):
    info = tap.leaves[name]
    return [*args, bytes(info.script), bytes([info.version | tap.negflag]) + tap.internal_pubkey + info.merklebranch]


def template_hash(sequences, outputs):
    """SHA256 of what the template leaf collates: version 2, locktime 0, this input at index 0, no annex."""
    pre = struct.pack(f"<III{len(sequences)}I", 2, 0, len(sequences), *sequences)
    pre += struct.pack("<I", len(outputs)) + b"".join(o.serialize() for o in outputs)
    return sha256(pre + bytes(5))


def check_blocks(*delays):
    """BIP 68 reads only the low 16 bits and two flags, so a larger number would be another delay."""
    assert all(0 < n < 1 << 16 for n in delays)


class FixedTemplateVault:
    """Vault -> unvault -> {hot after delay, cold}, every covenant step a template.

    Wang's shapes: the trigger has 2 inputs (vault, fee) and 2 outputs (unvault, change with a
    fixed amount and script); the cold spend 2 inputs and 1 output. Only the fee input's outpoint
    and amount are free.
    """

    def __init__(self, *, hot, cold_spk, change_spk, vault_amount, change_amount, delay):
        check_blocks(delay)
        self.seq = seq = 0xFFFFFFFD
        self.cold_out = CTxOut(vault_amount, cold_spk)
        self.unvault_tap = taproot_construct(NUMS, tree(
            hot=leaf("hot_key", hot=hot, delay=delay),
            cold=leaf("template", hash=template_hash([seq, seq], [self.cold_out]))))
        self.trigger_outputs = [CTxOut(vault_amount, self.unvault_tap.scriptPubKey), CTxOut(change_amount, change_spk)]
        self.vault_tap = taproot_construct(NUMS, tree(vault=leaf("template", hash=template_hash([seq, seq], self.trigger_outputs))))


class GsrVault:
    """The vault output's internal key is the unvault tree's root, which the triggers read. A root is a
    valid key half of the time, so max_fee is lowered by the fewest sats that make it one."""

    def __init__(self, *, hot, watch, cold_spk, delay, max_fee, cooldown):
        check_blocks(delay, cooldown)
        self.cooldown = cooldown
        while True:
            recover = leaf("recover", cold_hash=sha256(cold_spk))
            recover_fee = leaf("recover_fee", cold_hash=sha256(cold_spk), watch=watch, max_fee=max_fee)
            # The unvault tree is fixed; d lives in its internal key.
            self.unvault_tree = tree(withdraw=leaf("withdraw", delay=delay), recover=recover,
                                     withdraw_fee=leaf("withdraw_fee", delay=delay, hot=hot, max_fee=max_fee), recover_fee=recover_fee)
            self.unvault_root = taproot_construct(NUMS, self.unvault_tree).merkle_root
            if tweak_add_pubkey(self.unvault_root, bytes(32)):
                break
            assert max_fee > 0, "no max_fee from the one given down to 0 makes the root a valid key"
            max_fee -= 1
        self.max_fee = max_fee
        self.trigger_args = dict(hot=hot, max_fee=max_fee, cooldown=cooldown)
        self.vault_tree = tree(trigger=leaf("trigger", **self.trigger_args), partial=leaf("partial", **self.trigger_args),
                               recover=recover, recover_fee=recover_fee)
        self.vault_tap = taproot_construct(self.unvault_root, self.vault_tree)

    def unvault_tap(self, d):
        return taproot_construct(datatweak(d), self.unvault_tree)


class MergeVault(GsrVault):
    """GsrVault plus three merge leaves; the single-coin leaves sit one level deeper."""

    def __init__(self, *, bound, **kw):
        super().__init__(**kw)
        cold = dict(cold_hash=sha256(kw["cold_spk"]), bound=bound)
        self.vault_tap = taproot_construct(self.unvault_root, [self.vault_tree, tree(
            merge_trigger=leaf("merge_trigger", **self.trigger_args, bound=bound), merge_recover=leaf("merge_recover", **cold),
            merge_recover_fee=leaf("merge_recover_fee", **cold, watch=kw["watch"], max_fee=self.max_fee))])


class RateLimitedWallet:
    def __init__(self, *, hot, watch, cold_spk, limit, period, max_fee):
        check_blocks(period)
        self.period = period
        # A spending wallet that anyone could push to cold storage would be a denial of service, so
        # its recovery needs the watchtower key.
        self.tree = tree(spend=leaf("rl_spend", hot=hot), new_period=leaf("rl_new_period", hot=hot, limit=limit, period=period),
                         recover=leaf("recover_fee", cold_hash=sha256(cold_spk), watch=watch, max_fee=max_fee))

    def tap(self, left):
        return taproot_construct(datatweak(num_bytes(left)), self.tree)


# --- negative controls -------------------------------------------------------------------------
class WeakPairingVault(GsrVault):
    """The trigger checks output 0 instead of the output at the current index, so two inputs can
    share one unvault output."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.vault_tap = taproot_construct(self.unvault_root, tree(trigger=leaf("weak_trigger", **self.trigger_args)))


class WeakMergeVault(GsrVault):
    """A merge recovery without the anchor check."""

    def __init__(self, *, bound, **kw):
        super().__init__(**kw)
        self.vault_tap = taproot_construct(self.unvault_root, tree(merge_recover=leaf("weak_merge_recover", cold_hash=sha256(kw["cold_spk"]), bound=bound)))
