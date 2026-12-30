# Encoding requirements in Z3

How to turn a requirement into an SMT proof that meets the `PROVED` checklist in [formal-reasoning.md](formal-reasoning.md) §4.2. The helper is [../tools/z3_guards.py](../tools/z3_guards.py). It proves a guard's logic; to show the guard is wired to every path to the protected operation, generate the entry-point model first ([model-generation.md](model-generation.md)).

## 1. Which requirements fit

Try SMT first for any requirement whose deciding logic is a **small piece of code you can point at**:

| Requirement shape | Encode as | Typical property |
|---|---|---|
| Authorization / credential checks | Guard function over `(credential, configured secret)` | Passing the guard implies the credential is present, non-empty and equals the secret |
| Feature-flag and environment gates (dev-only endpoints, mock modes, debug) | Guard over boolean flags | Handler reachable implies the allowed flag combination |
| Startup/config validators | Guard over strings and ints (`len`, comparisons) | Validator passes implies key length, non-default, flag consistency |
| Input validators (allow/deny lists, ranges) | Guard over ints/strings; for regex or IP/CIDR logic, encode by hand with `z3.Re` or bit-vectors | Accepted input implies it lies in the allowed set |
| Access policies (IAM, RBAC tables, firewall rules) | Rules as Z3 constraints | `policy AND bad_request` is unsat |
| State machines with a small state set | Transition relation + inductive invariant | `Init => Inv` and `Inv AND Next => Inv'` |
| Rate or attempt limits | Counters as Ints, transitions as constraints | No reachable state exceeds the bound |

Poor fits (use manual dataflow reasoning, mark `ARGUED`, and use CodeQL/Semgrep as `Tool support`):
whole-program taint ("no path from input to sink"), anything depending on framework internals, I/O, concurrency without a model, crypto strength, and DNS or network behaviour.

For requirements that mix both (for example "only admins can approve"), split them. SMT proves the guard's logic. The part about the guard being wired to every route is a structural fact. Check it with an AST scan and register it as an assumption.

## 2. Workflow

1. **Check the tool is available**: `python -c "import z3; print(z3.get_version_string())"`. If it's missing, tell the user and ask before installing. Suggested: a dedicated virtual environment outside the target repo (`python -m venv <dir>` then `<dir>/bin/pip install z3-solver`). Never install into the target's own environment.
2. **Extract the real guard.** `tree = z3_guards.parse_file(path)`; `fn = z3_guards.find_function(tree, "name")`. If the function mixes guards with other logic, cut it down with `guard_function_from(fn, keep=...)` and say in the verdict what was cut and why the rest can't affect the property.
3. **Declare the inputs**: `env = z3_guards.Env(token="optstr", admin_token="optstr", dev_mode="bool", n="int", key="str")`. Names must match the identifiers in the code (for attributes like `settings.dev_mode`, the last component is used).
4. **State the property** as a Z3 formula over `env`, in terms of the *requirement*, not of the code. If you write the property by copying the guard's own condition, the proof is circular. For example, "an admin request passes only if the header equals the configured token", not "the condition `not x or not compare` is false".
5. **Prove**: `z3_guards.prove(fn, env, prop, name="SR-013-P1", liveness=..., assume=..., mutant_dir="proofs/mutants")`. Print `result.lines` into the `.out.txt`.
6. **Read the mutation report.** At least one mutant must be rejected, or the proof may be vacuous. A **SURVIVED** mutant is either equivalent (say why) or shows the property doesn't depend on that part of the guard. Both belong in the verdict.
7. **Register assumptions** for everything outside the model (§3), back each with an AST or grep check where you can, and put the script, its command, version, and raw output in `proofs/`.
8. **Write the verdict** as `PROVED (of model proofs/<script>)`, then run the self-refutation pass (formal-reasoning.md §5).

If `prove` raises `Unsupported`, don't weaken the check to make it run. Either encode that part by hand in Z3, or fall back to `ARGUED`.

## 3. Assumptions you will almost always need to register

- The guard is on **every** route or entry point that reaches the protected operation (AST check of decorators and `Depends`, plus one `include_router`).
- The framework runs the guard before the handler and stops on `raise`.
- `settings`/config objects are not reassigned at runtime (grep for assignments).
- `hmac.compare_digest` on `str` is equality for ASCII and raises (fails closed) otherwise. The helper models it as `==`.
- Header or parameter parsing doesn't transform the value between the wire and the guard (whitespace stripping, case folding, repeated headers).
- The deployed configuration matches what the proof assumed (for example, the proof is scoped with `assume(dev_mode == False)`, and whether production really runs that way is a separate requirement).

## 4. Pitfalls

- **Vacuous proofs:** an over-strict guard that denies everything satisfies any safety property. The liveness check is mandatory, so always pass `liveness=`.
- **Circular properties** (see step 4).
- **Scope creep in `assume`:** every `assume` narrows what is proved. Report it in the verdict.
- **Strings:** Z3 strings are sequences of characters with no encoding; `len` counts characters, not bytes. If the code uses bytes or normalizes Unicode, say so.
- **Self-test:** after changing the helper, run `python -I -B tools/selftest_z3_guards.py`. It must print `SELFTEST OK`.
