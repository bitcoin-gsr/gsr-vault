"""Compiles the leaves of vault.gsr: inlines functions, turns OP_TX field names into selectors,
schedules the pieces with `gsr schedule`, joins them and compresses loops with `gsr compress`.

Scheduling takes seconds to minutes, so every result is kept in vault.lock.json, keyed by the
program text, and checked without searching when they are used (`gsr schedule --verify`,
`gsr unroll`). Keys, hashes and scripts are placeholders in there; the finished script gets the
real bytes, which have the same length, and goes through `gsr check`.
"""
import json
import os
import re
import subprocess
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
GSR = os.environ.get("GSR", os.path.join(os.path.dirname(HERE), "gsr-tooling", "target", "release", "gsr"))
SOURCE, LOCK = os.path.join(HERE, "vault.gsr"), os.path.join(HERE, "vault.lock.json")

# OP_TX fields in the order it pushes them: name -> (selector byte, bit)
FIELDS = {
    "collate": (1, 0x01), "version": (1, 0x02), "locktime": (1, 0x04), "n_in": (1, 0x10),
    "in.amount": (4, 0x04), "in.spk": (4, 0x08), "in.sequence": (4, 0x20),
    "n_out": (1, 0x40), "out.amount": (5, 0x01), "out.spk": (5, 0x02),
    "index": (2, 0x01), "annex": (2, 0x02), "internal_key": (2, 0x20), "root": (2, 0x40),
}


def gsr(*args, data):
    r = subprocess.run([GSR, *args], input=data, text=True, capture_output=True)
    if r.returncode:
        raise ValueError(f"gsr {' '.join(args)}: {r.stdout}{r.stderr.strip()}\n{data}")
    return r.stdout.strip()


def op_tx(fields):
    """(instructions, scope operands, positions of the fields in push order) of one OP_TX call."""
    selector, index, rank = bytearray(6), {}, []
    for f in fields:
        m = re.fullmatch(r"(in|out)(?:\[(\*|\w+)\])?\.(\w+)", f)
        if m:
            assert index.setdefault(m[1], m[2]) == m[2], f"{f}: one OP_TX selects one scope of inputs and one of outputs"
            f = f"{m[1]}.{m[3]}"
        byte, bit = FIELDS[f]
        assert not selector[byte] & bit, f"{f} twice"
        selector[byte] |= bit
        rank.append(list(FIELDS).index(f))
    scope = {side: {None: 1, "*": 2}.get(i, 3) for side, i in index.items()}
    selector[3] = scope.get("in", 0) << 4 | scope.get("out", 0)
    operands = [i for side, i in index.items() if scope[side] == 3]
    assert len(set(operands)) <= 1, f"{operands}: two different indexes are not handled"
    return f"0x{selector.hex()} TX", operands, sorted(range(len(fields)), key=rank.__getitem__)


def parse(path):
    """{name: (kind, parameters, results, body lines)}"""
    defs, body = {}, None
    for line in open(path):
        line = line.split("#")[0].rstrip()
        if line and not line[0].isspace():
            kind, name, params, results = re.fullmatch(r"(fn|leaf|part) (\w+)\((.*?)\)(?: -> (.*))?", line).groups()
            assert name not in defs, f"{name} is defined twice"
            assert not name[-1].isdigit(), f"{name}: the number of the call follows"   # names of inlined values
            body = []
            defs[name] = (kind, params.split(), (results or "").split(), body)
        elif line:
            body.append(line.strip())
    return defs


class Expander:
    """Turns a leaf into pieces: ("schedule", program), ("asm", instructions) or ("repeat", (count, pieces))."""

    def __init__(self, defs):
        self.defs, self.calls = defs, 0

    @staticmethod
    def code(text, consts):
        text = re.sub(r"'(\w+)'", lambda m: "0x" + m[1].encode().hex(), text)
        return re.sub(r"\$(\w+)", lambda m: consts[m[1]], text)

    def pieces(self, body, consts):
        out, i = [], 0
        while i < len(body):
            line = body[i]
            word, _, rest = line.partition(" ")
            if word == "asm":
                parts = [p.strip() for p in rest.split(";")]
                assert not re.search(r"\[(?!\*\])", rest), f"{line}: an index is a value"
                out.append(("asm", " ".join(op_tx(p.split()[1:])[0] if p.startswith("tx ") else self.code(p, consts) for p in parts)))
            elif word == "repeat":
                end = body.index("end", i)
                out.append(("repeat", (int(self.code(rest, consts)), self.pieces(body[i + 1:end], consts))))
                i = end
            elif word == "use":
                name, args = re.fullmatch(r"(\w+)\((.*)\)", rest).groups()
                _, params, _, sub = self.defs[name]
                out += self.pieces(sub, dict(zip(params, self.code(args, consts).split(), strict=True)))
            elif word == "in":
                # Two programs in a row must agree on the stack; across `asm` and `repeat` the author checks it.
                assert not (out and out[-1][0] == "schedule"), f"{line}: join it with the program before"
                out.append(("schedule", line + "\n"))
            else:
                kind, program = out.pop()
                assert kind == "schedule", f"{line}: not after `in`"
                out.append((kind, program + "".join(s + "\n" for s in self.step(line, {}, consts, ""))))
            i += 1
        return out

    def step(self, line, names, consts, prefix):
        """One source line as program lines; names not in `names` get `prefix`."""
        def value(n):
            return names.setdefault(n, prefix + n)

        def values(text):
            return [value(n) for n in text.split()]
        if line.split()[0] == "out":
            return [line]
        left, _, right = line.rpartition(" = ") if " = " in line else ("", "", line.removeprefix("= "))
        call = re.fullmatch(r"(\w+)\((.*)\)", right)
        if right.startswith("tx "):
            fields = right.split()[1:]
            code, operands, order = op_tx(fields)
            results = values(left)
            assert len(results) == (1 if "collate" in fields else len(fields)), line
            ordered = results if "collate" in fields else [results[k] for k in order]
            return [f"{' '.join(ordered)} = {' '.join(map(value, operands))} : {code}"]
        if call:
            _, params, results, body = self.defs[call[1]]
            self.calls += 1
            inner, inner_consts, lines = {}, {}, []
            sub = f"{call[1]}{self.calls}_"
            for p, a in zip(params, call[2].split(), strict=True):
                a_const = self.code(a, consts) if a.startswith("$") else None
                if p.startswith("$"):
                    assert a_const, f"{line}: {p} is a constant"
                    inner_consts[p[1:]] = a_const
                elif a_const:                        # a constant for a value: push it
                    inner[p] = sub + p
                    lines.append(f"{sub}{p} = : {a_const}")
                else:
                    inner[p] = value(a)
            inner.update(zip(results, values(left), strict=True))
            for ln in body:
                lines += self.step(ln, inner, inner_consts, sub)
            return lines
        operands, _, code = right.partition(":")
        return [f"{' '.join(values(left))} = {' '.join(values(operands))} : {self.code(code.strip(), consts)}"]


def assemble(text):
    """Literal instructions as bytes: opcodes, data and the numbers 0 to 16."""
    from test_framework import script
    assert all(int(t) <= 16 for t in text.split() if t.isdigit()), text
    return bytes(script.CScript([bytes.fromhex(t[2:]) if t.startswith("0x") else int(t) if t.isdigit()
                                 else getattr(script, "OP_" + t) for t in text.split()]))


def placeholder(name, size):
    """Stands for a constant of `size` bytes. A short one could coincide with other data."""
    assert size >= 20, name
    return (name.encode() * size)[:size]


def check_schedule(program, script):
    with tempfile.NamedTemporaryFile("w", suffix=".hex") as f:
        f.write(script)
        f.flush()
        gsr("schedule", "--verify", f.name, data=program)


def check_compress(plain, script):
    if gsr("unroll", data=script) != plain:
        raise ValueError("does not unroll to the script it was made from")


class Compiler:
    def __init__(self):
        self.defs = parse(SOURCE)
        self.lock = json.load(open(LOCK)) if os.path.exists(LOCK) else {"schedule": {}, "compress": {}}
        self.checked, self.leaves = set(), {}

    def locked(self, kind, text):
        """The result of `gsr <kind>` on this text, from the lock if it is there; checked either way."""
        if text not in self.lock[kind]:
            self.lock[kind][text] = gsr(kind, data=text)
            new = f"{LOCK}.{os.getpid()}"
            with open(new, "w") as f:
                json.dump(self.lock, f, indent=1)
            os.replace(new, LOCK)
        if text not in self.checked:
            {"schedule": check_schedule, "compress": check_compress}[kind](text, self.lock[kind][text])
            self.checked.add(text)
        return self.lock[kind][text]

    def join(self, pieces):
        out = ""
        for kind, piece in pieces:
            if kind == "schedule":
                out += self.locked(kind, piece)
            elif kind == "asm":
                out += assemble(piece).hex()
            else:
                out += piece[0] * self.join(piece[1])
        return out

    def leaf(self, name, **params):
        """The script of a leaf with these constants (bytes or ints)."""
        kind, declared, _, body = self.defs[name]
        sizes = dict(p.partition(":")[::2] for p in declared)
        assert kind == "leaf" and set(sizes) == set(params), (name, declared, list(params))
        for p, size in sizes.items():
            assert not size or isinstance(params[p], bytes) and len(params[p]) == int(size), f"{name}: {p} has {size} bytes"
        unused = [p for p in sizes if not re.search(rf"\${p}\b", " ".join(body))]
        assert not unused, (name, unused)
        stand_in = {p: placeholder(p, len(v)) for p, v in params.items() if isinstance(v, bytes)}
        pieces = Expander(self.defs).pieces(body, {p: "0x" + stand_in[p].hex() if p in stand_in else str(v) for p, v in params.items()})
        script = self.join(pieces)
        if any(kind == "repeat" for kind, _ in pieces):
            script = self.locked("compress", script)
        self.leaves[name] = script
        script = bytes.fromhex(script)
        for p, h in stand_in.items():
            assert script.count(h) == 1, (name, p)
            script = script.replace(h, params[p])
        gsr("check", "--deny", "warnings", data=script.hex())
        return script


COMPILER = Compiler()
leaf = COMPILER.leaf


def listing():
    """Every leaf compiled so far, as `gsr disasm` shows it, with placeholders for keys, hashes and scripts."""
    return "\n".join(f"### {name}\n{gsr('disasm', data=script)}\n" for name, script in COMPILER.leaves.items())
