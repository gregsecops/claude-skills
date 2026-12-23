# Generating models of the software

Formal verification needs a *model*: a precise, finite description of the software that a solver can reason about. Hand-copying code into a model is error-prone, and a reviewer can't check it. So this skill generates models **from the source** with small tools, and the verifier then proves properties of those models.

There are two generators. Use them in this order.

| Tool | Models | Proves (with Z3) | Best for |
|---|---|---|---|
| `tools/model_extract.py` | The whole codebase: functions, call graph, routes, the guards in front of each route, which routers are mounted | Every route that can reach a sensitive operation is protected by a required guard | "Is every entry point protected?" (authn/authz coverage, admin-only operations, gated destructive actions) |
| `tools/z3_guards.py` | One guard function's logic (`if <test>: raise`) | The guard lets a call through only when the property holds | "Is this check itself correct?" (credential checks, flag gates, config and input validators) |

They answer complementary questions. `model_extract` shows that a guard is **wired to every path** to the protected operation. `z3_guards` shows the guard **itself is correct**. Together they discharge a requirement like "only admins can approve drafts" without leaving a gap between the two halves. Alone, each leaves one half as an assumption.

## Workflow

1. **Extract** the model once per scope and keep it in the output directory. The model is JSON, so it can be diffed after a change.
   `python tools/model_extract.py extract <root> --out security-review/proofs/model.json`
   Read `model["warnings"]`. Skipped or unresolved files weaken every verdict that depends on them, so list them in the report.
2. **Look at the matrix**: `python tools/model_extract.py matrix security-review/proofs/model.json` shows the route × guard table. It's a good map of entry points for the requirements phase, and it checks your coverage statement for "every entry point".
3. **Name the property** in terms of the requirement: which function names count as the guard (`--guards`), which operations are sensitive (`--sinks`). Sink names match both defined functions and external calls, such as `execute`, `delete`, `send_email`, `subprocess.run` (use the attribute name).
   `python tools/model_extract.py check security-review/proofs/model.json --guards require_operator --sinks approve,send_notice`
4. **Prove the guard's logic** with `z3_guards` (see [z3-encoding.md](z3-encoding.md)) for each guard you relied on in step 3.
5. **Record**: model file, the commands, raw output, tool versions, and assumptions (below), all in `proofs/`. The verdict is `PROVED (of model)` only if every item in formal-reasoning.md §4.2 holds.

## Reading the result

- `unsat` (no violation derivable) plus BFS agreement plus non-vacuous: the model has no unguarded route to a sink.
- `sat` or `VIOLATIONS FOUND`: a **lead**, not a finding. The call graph is an over-approximation: a call to `x.get()` is linked to every function named `get`. Read the printed path, check each hop in the code, and apply the counterexample requirements in formal-reasoning.md §6 before reporting `REFUTED`. If a hop is infeasible, record why, and refine the check (for example, a narrower sink name or an excluded module) and re-run. Do not hide the lead.
- `non_vacuous: False`: no route reaches the sink at all. Your sink names are probably wrong. This is **not** a proof.

## Assumptions to register

- The call graph captures every call that matters: no `getattr`/string dispatch, no calls made by the framework outside the AST (middleware, signals, ORM events), no code outside `<root>`.
- The framework runs `Depends(...)` guards before the handler and stops on `raise`.
- Guard names are unambiguous (two different functions named `require_operator` would be conflated).
- Routers that were not resolved or mounted are still treated as reachable (the check includes them), so `unmounted` routes can only add false leads, never hide violations.
- Extraction covered the languages used. Only Python is supported. For other languages, say what was not modelled and cap the verdict at `ARGUED`.

## Extending the generators

Both tools fail loudly on constructs they don't understand (`Unsupported`, or a warning in the model) and never guess. When you meet a pattern they don't model, prefer adding a small, tested extractor over a one-off model. Add a case to the matching `selftest_*.py` using synthetic code only, and re-run both self-tests.

## Candidates for new generators

Not built yet; each follows the same pattern (extract from source, translate to Z3, add positive controls): state machines (status enums and their transitions) for invariant proofs, config-key dependency tables, SQL/ORM access paths, IaC policy documents (IAM, security groups) for satisfiability checks.

## Keep real application code out of this skill

The skill is public. Example inputs in tools and docs must be synthetic. Before committing changes to the skill, run `tools/check_no_leak.py` against any private repo you analysed (see that file's docstring). Review output and proof artifacts of real runs belong with the target, not here.
