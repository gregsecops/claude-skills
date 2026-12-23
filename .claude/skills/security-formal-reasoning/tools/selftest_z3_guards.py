"""Self-test for z3_guards.py using synthetic guards (no real application code).

Run:  python -I -B selftest_z3_guards.py        (needs z3-solver)
Expected last line: SELFTEST OK
"""
import ast
import pathlib
import sys

import z3

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import z3_guards as G  # noqa: E402

ADMIN = '''
def require_operator(token, admin_token):
    """doc"""
    if not admin_token:
        raise HTTPException(404)
    if not token or not hmac.compare_digest(token, admin_token):
        raise HTTPException(403)
'''

KEYS = '''
def validate(secret, dev_mode):
    if len(secret) < 32 and not dev_mode:
        raise ValueError("short key")
'''

WEAK = '''
def weak_admin(token, admin_token):
    if token != "":
        raise HTTPException(403)
'''

BADSHAPE = '''
def handler(x):
    y = x + 1
    if not x:
        raise ValueError()
'''

failures = []


def expect(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        failures.append(msg)


def fn_of(src):
    return G.find_function(ast.parse(src), ast.parse(src).body[0].name)


print("1. admin guard: token configured AND header equals it")
env = G.Env(token="optstr", admin_token="optstr")
tok, adm = env["token"], env["admin_token"]
r = G.prove(
    fn_of(ADMIN), env,
    lambda e: z3.And(adm.truthy(), z3.Not(tok.none), tok.v == adm.v),
    name="P-admin",
    liveness=lambda e: z3.And(adm.truthy(), z3.Not(tok.none), tok.v == adm.v),
)
print("\n".join(r.lines))
expect(r.ok, "real admin guard proved, live, and mutants rejected")

print("2. key-length validator: in non-dev, passing implies len >= 32")
env = G.Env(secret="str", dev_mode="bool")
r = G.prove(
    fn_of(KEYS), env,
    lambda e: z3.Length(env["secret"].v) >= 32,
    name="P-keylen",
    assume=lambda e: z3.Not(env["dev_mode"].v),
    liveness=lambda e: z3.Length(env["secret"].v) == 40,
)
print("\n".join(r.lines))
expect(r.ok, "key-length validator proved under assume(dev_mode=False)")

print("3. weak guard must be REFUTED with a counterexample")
env = G.Env(token="optstr", admin_token="optstr")
tok, adm = env["token"], env["admin_token"]
r = G.prove(fn_of(WEAK), env, lambda e: z3.And(adm.truthy(), tok.v == adm.v), name="P-weak")
print("\n".join(r.lines))
expect(not r.ok and any("counterexample" in l for l in r.lines), "weak guard is refuted and a counterexample is printed")

print("4. unsupported statement shape fails loudly, never silently")
try:
    G.passes(fn_of(BADSHAPE), G.Env(x="int"))
    expect(False, "should have raised Unsupported")
except G.Unsupported as e:
    expect("not `if <test>: raise`" in str(e), "Unsupported raised with an explanatory message")

print("5. mutation 'drop not' really changes semantics")
muts = dict(G.mutants(fn_of(KEYS)))
dropped = [m for d, m in muts.items() if d.startswith("drop not")]
env = G.Env(secret="str", dev_mode="bool")
orig, mut = G.passes(fn_of(KEYS), env), G.passes(dropped[0], env)
s = z3.Solver(); s.add(orig != mut)
expect(s.check() == z3.sat, "dropped-not mutant is not equivalent to the original")

print("\nSELFTEST", "OK" if not failures else f"FAILED {failures}")
sys.exit(1 if failures else 0)
