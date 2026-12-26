"""z3_guards: prove properties of guard code with Z3, extracted from real source.

A "guard function" here is a function whose body is a sequence of
    if <test>: raise ...
statements (the request is allowed through iff none of the tests fires). That shape covers most
authorization checks, config validators, feature-flag gates and input validators.

What this tool does
  1. Parses real source with `ast` (nothing is retyped by hand, so the model is tied to the code).
  2. Translates the tests into Z3 (booleans, ints, strings, Optional[str], len(), comparisons,
     hmac.compare_digest as equality).
  3. Proves  passes(guard) AND NOT property  is UNSAT          -> PROVED (of this model)
  4. Checks a liveness case is SAT                              -> guard is not just "deny all"
  5. Positive control: applies every single-site mutation (swap and/or, drop `not`, flip a
     comparison) and re-checks. A mutant that Z3 still calls UNSAT *survived*: it is either
     equivalent to the original (fine, say so) or evidence the property does not depend on that
     part of the guard (worth reporting).

What it does NOT do (record these as assumptions A-###, support them with AST/grep, call the
verdict "PROVED (of model)"): that the guard is wired to every entry point, that the framework
runs it first, that settings are not reassigned at runtime, library semantics beyond those listed.

Safe by construction: reads source files, makes no network calls, writes nothing unless you pass
mutant_dir. Requires only the standard library and z3-solver.
"""
from __future__ import annotations

import ast
import copy
import pathlib
from dataclasses import dataclass
from typing import Callable, Iterable

import z3


# --------------------------------------------------------------------------- symbols
class Sym:
    """A typed symbolic input. kind: bool | int | str | optstr (Optional[str])."""

    def __init__(self, name: str, kind: str):
        self.name, self.kind = name, kind
        if kind == "bool":
            self.v = z3.Bool(name)
        elif kind == "int":
            self.v = z3.Int(name)
        elif kind in ("str", "optstr"):
            self.v = z3.String(name)
            self.none = z3.Bool(name + "_is_none") if kind == "optstr" else z3.BoolVal(False)
        else:
            raise ValueError(f"unknown kind {kind!r}")

    def truthy(self):
        if self.kind == "bool":
            return self.v
        if self.kind == "int":
            return self.v != 0
        return z3.And(z3.Not(self.none), self.v != z3.StringVal(""))


class Env(dict):
    """name -> Sym. Attribute access like `settings.dev_mode` is looked up by its last component."""

    def __init__(self, **kinds: str):
        super().__init__({n: Sym(n, k) for n, k in kinds.items()})

    def sym(self, node: ast.AST) -> Sym:
        key = node.attr if isinstance(node, ast.Attribute) else node.id
        if key not in self:
            raise Unsupported(f"name {key!r} is not declared in the Env; declared: {sorted(self)}")
        return self[key]


class Unsupported(Exception):
    """Source uses a construct the translator does not model. Never guess: fail loudly."""


_CMP = {
    ast.Eq: lambda a, b: a == b,
    ast.NotEq: lambda a, b: a != b,
    ast.Lt: lambda a, b: a < b,
    ast.LtE: lambda a, b: a <= b,
    ast.Gt: lambda a, b: a > b,
    ast.GtE: lambda a, b: a >= b,
}


# --------------------------------------------------------------------------- translation
def val(node: ast.AST, env: Env):
    """Translate a value expression."""
    if isinstance(node, (ast.Name, ast.Attribute)):
        return env.sym(node).v
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool):
            return z3.BoolVal(node.value)
        if isinstance(node.value, int):
            return z3.IntVal(node.value)
        if isinstance(node.value, str):
            return z3.StringVal(node.value)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "len" and len(node.args) == 1:
        return z3.Length(val(node.args[0], env))
    raise Unsupported(f"value expression: {ast.unparse(node)}")


def boolean(node: ast.AST, env: Env):
    """Translate a test expression (truthiness context)."""
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return z3.Not(boolean(node.operand, env))
    if isinstance(node, ast.BoolOp):
        parts = [boolean(v, env) for v in node.values]
        return z3.And(*parts) if isinstance(node.op, ast.And) else z3.Or(*parts)
    if isinstance(node, (ast.Name, ast.Attribute)):
        return env.sym(node).truthy()
    if isinstance(node, ast.Constant) and isinstance(node.value, bool):
        return z3.BoolVal(node.value)
    if isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in _CMP:
        # `x is None` / `x is not None` on an optstr
        return _CMP[type(node.ops[0])](val(node.left, env), val(node.comparators[0], env))
    if isinstance(node, ast.Compare) and len(node.ops) == 1 and isinstance(node.ops[0], (ast.Is, ast.IsNot)):
        c = node.comparators[0]
        if isinstance(c, ast.Constant) and c.value is None:
            s = env.sym(node.left)
            if s.kind != "optstr":
                raise Unsupported(f"`is None` on non-optstr {s.name}")
            return s.none if isinstance(node.ops[0], ast.Is) else z3.Not(s.none)
    if isinstance(node, ast.Call) and ast.unparse(node.func) in ("hmac.compare_digest", "secrets.compare_digest"):
        a, b = node.args
        return val(a, env) == val(b, env)  # assumption: equals == for ASCII str; non-ASCII raises (fails closed)
    raise Unsupported(f"test expression: {ast.unparse(node)}")


def passes(fn: ast.FunctionDef | ast.AsyncFunctionDef, env: Env):
    """Z3 formula: the call gets past the guard (no `if test: raise` fires)."""
    conds = []
    for st in fn.body:
        if isinstance(st, ast.Expr) and isinstance(st.value, ast.Constant):
            continue  # docstring
        if isinstance(st, ast.If) and not st.orelse and st.body and all(isinstance(x, ast.Raise) for x in st.body):
            conds.append(z3.Not(boolean(st.test, env)))
        elif isinstance(st, (ast.Return, ast.Pass)) and not getattr(st, "value", None):
            continue
        else:
            raise Unsupported(
                f"statement at line {st.lineno} is not `if <test>: raise`: {ast.unparse(st)[:80]!r}. "
                "Extract only the guard statements into a function, or encode this by hand."
            )
    return z3.And(*conds) if conds else z3.BoolVal(True)


# --------------------------------------------------------------------------- source helpers
def parse_file(path: str | pathlib.Path) -> ast.Module:
    return ast.parse(pathlib.Path(path).read_text(encoding="utf-8-sig"))  # utf-8-sig tolerates a BOM


def find_function(tree: ast.AST, name: str):
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name:
            return n
    raise LookupError(f"function {name!r} not found")


def guard_function_from(fn, keep: Callable[[ast.stmt], bool]):
    """Return a copy of `fn` whose body keeps only statements where keep(stmt) is True
    (use this to cut a long handler down to its leading guard statements)."""
    g = copy.deepcopy(fn)
    g.body = [s for s in g.body if keep(s)]
    return g


# --------------------------------------------------------------------------- mutation
def _sites(fn):
    return [
        n for n in ast.walk(fn)
        if isinstance(n, ast.BoolOp)
        or (isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not))
        or (isinstance(n, ast.Compare) and len(n.ops) == 1 and type(n.ops[0]) in _CMP)
    ]


_FLIP = {ast.Eq: ast.NotEq, ast.NotEq: ast.Eq, ast.Lt: ast.GtE, ast.GtE: ast.Lt, ast.Gt: ast.LtE, ast.LtE: ast.Gt}


def mutants(fn) -> Iterable[tuple[str, ast.AST]]:
    """Yield (description, mutated copy) for every single-site mutation of the guard."""
    for i, site in enumerate(_sites(fn)):
        m = copy.deepcopy(fn)
        target = _sites(m)[i]
        before = ast.unparse(target)
        if isinstance(target, ast.BoolOp):
            target.op = ast.Or() if isinstance(target.op, ast.And) else ast.And()
            what = "swap and/or"
        elif isinstance(target, ast.UnaryOp):
            # replace `not X` by X: rewrite in place as `not (not X)`, which is X
            target.operand = ast.UnaryOp(op=ast.Not(), operand=target.operand)
            what = "drop not"
        else:
            target.ops = [_FLIP[type(target.ops[0])]()]
            what = "flip comparison"
        ast.fix_missing_locations(m)
        yield f"{what}: {before}", m


# --------------------------------------------------------------------------- driver
@dataclass
class Result:
    ok: bool
    lines: list[str]


def _is(solver, expect: str):
    got = str(solver.check())
    return got == expect, got, solver


def prove(
    fn,
    env: Env,
    prop: Callable[[Env], "z3.BoolRef"],
    *,
    name: str,
    liveness: Callable[[Env], "z3.BoolRef"] | None = None,
    assume: Callable[[Env], "z3.BoolRef"] | None = None,
    mutant_dir: str | pathlib.Path | None = None,
) -> Result:
    """Prove `passes(fn) => prop`, check liveness, and run mutation controls. Returns a printable Result.

    prop     : property that must hold whenever the guard lets the call through.
    liveness : a condition under which the guard SHOULD let the call through (must be SAT).
    assume   : environment constraint (e.g. `lambda e: e['dev_mode'] == False` to scope the proof).
    """
    lines, ok = [], True
    a = assume(env) if assume else z3.BoolVal(True)
    g = passes(fn, env)

    s = z3.Solver()
    s.add(a, g, z3.Not(prop(env)))
    good, got, _ = _is(s, "unsat")
    ok &= good
    lines.append(f"  [{'ok' if good else 'FAIL'}] {name}: guard AND NOT property is {got} (want unsat)")
    if got == "sat":
        lines.append(f"        counterexample: {s.model()}")

    if liveness is not None:
        s = z3.Solver()
        s.add(a, g, liveness(env))
        good, got, _ = _is(s, "sat")
        ok &= good
        lines.append(f"  [{'ok' if good else 'FAIL'}] liveness: guard can let a legitimate call through: {got} (want sat)")

    killed, survived = 0, []
    out = []
    for desc, m in mutants(fn):
        try:
            gm = passes(m, env)
        except Unsupported:
            continue
        s = z3.Solver()
        s.add(a, gm, z3.Not(prop(env)))
        if str(s.check()) == "sat":
            killed += 1
            out.append(f"{desc}\n    witness: {s.model()}")
        else:
            survived.append(desc)
        if mutant_dir:
            d = pathlib.Path(mutant_dir)
            d.mkdir(parents=True, exist_ok=True)
            tag = "killed" if str(s.check()) == "sat" else "survived"
            (d / f"{name.split()[0]}.{tag}.txt").open("a", encoding="utf-8").write(f"# {desc}\n{ast.unparse(m)}\n\n")
    total = killed + len(survived)
    good = killed >= 1  # at least one mutant must be rejected, else the proof may be vacuous
    ok &= good
    lines.append(f"  [{'ok' if good else 'FAIL'}] positive control: {killed}/{total} single-site mutants rejected by Z3 (need >= 1)")
    for o in out:
        lines.append(f"      killed  - {o}")
    for d in survived:
        lines.append(f"      SURVIVED - {d}   (equivalent mutant, or the property does not depend on this part: explain in the verdict)")
    return Result(ok, lines)
