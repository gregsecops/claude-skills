# Formal Reasoning Method

How the verifier decides whether code meets a security requirement, and how much evidence each verdict needs.

The principles come from industrial practice (Cook, *Formal Reasoning About the Security of Amazon Web Services*, CAV 2018):

- **Search vs. check.** Finding a proof is heuristic; checking one should be mechanical. Every verdict must be written so a second reader can re-check it step by step without redoing the search.
- **Track assumptions.** Proofs quietly assume things (the framework escapes output, the ORM parameterizes, the clock is monotonic, the config is the one in the repo). Unlisted assumptions turn into vulnerabilities later. Every one gets an `A-###` ID.
- **No false findings.** Tools and reviewers that report infeasible bugs get ignored. A `REFUTED` verdict needs a feasible counterexample, reachable from a real entry point.
- **Fixes, not findings.** A refutation is only finished when it states what condition a fix must establish.
- **Continuous.** Leave machine-checkable artifacts in `proofs/` with the exact command to re-run them, so the proof can be repeated on every change.
- **Say what was proved.** `PROVED` is reserved for results from a qualifying prover (§4.1). Scripts and queries that merely fail to find a violation support an `ARGUED` verdict but don't make it `PROVED`.

---

## 1. Formalize the requirement

Before reasoning, restate each `SR-###` as a property over program behaviour.

| Requirement shape | Formal shape | Example |
|---|---|---|
| "Only X may do Y" | Safety: for every execution reaching `Y`, an authorization check for `X` dominates it | For every path reaching `db.delete(invoice)`, `invoice.owner == session.user` was checked first |
| "Input never reaches Z unsanitized" | Taint: no path from source set S to sink set K avoids sanitizer set C | No path from `request.*` to `cursor.execute(str)` avoids parameter binding |
| "State machine never enters bad state" | Invariant: `Init ⇒ Inv` and `Inv ∧ Next ⇒ Inv'` | A session is never `active` once `revoked_at` is set |
| "Policy never allows Z" | Satisfiability: `Policy(req) ∧ Bad(req)` is UNSAT | No request with `principal != owner` is allowed on `s3:GetObject` |
| "Secret never leaves boundary" | Information flow / non-interference | No path from `config.API_KEY` to a log call, response body, or error message |
| "Operation is bounded" | Resource bound | Upload handler reads at most `MAX_BODY` bytes before rejecting |

Write the formal statement into `02-verification.md` next to the original requirement. If the requirement can't be formalized, send it back as ambiguous; don't guess.

---

## 2. Pick a technique

Use the cheapest technique that can decide the property. Tool-backed techniques are only used at `deep` depth, or when the tool is already installed. For guard-shaped requirements, see [z3-encoding.md](z3-encoding.md) and `tools/z3_guards.py`.

| Property class | Manual technique | Tool-backed (if available) |
|---|---|---|
| Injection, XSS, SSRF, path traversal, deserialization | Source → sink dataflow; enumerate all sources, sinks, and sanitizers; argue every path passes a sanitizer that fits the sink's context | CodeQL, Semgrep taint mode |
| Authentication / authorization | Build the route × role access matrix; prove the check **dominates** the sensitive operation on every path, including error and early-return paths | CodeQL control-flow queries; SMT encoding of the policy |
| IAM / RBAC / OPA / firewall policies | Enumerate allow rules; look for an allowed request that should be denied | Z3/cvc5 over SMT-LIB encoding; `conftest`; reachability as Datalog |
| Session, token, protocol, workflow state | Draw the state machine; prove the invariant is inductive (holds initially, and every transition preserves it) | TLA+/TLC, Alloy, P |
| Concurrency, TOCTOU, races | Identify shared state and interleavings; argue atomicity or a lock invariant | TLA+, language race detectors |
| Memory safety, integer overflow (C/C++/Rust/unsafe) | Bounds reasoning per index and arithmetic op | CBMC, Kani, KLEE |
| Crypto usage | Check algorithm, mode, key length, IV/nonce uniqueness, constant-time comparison, RNG source | Semgrep crypto rules |
| Secrets and configuration | Exhaustive enumeration of config, IaC, CI files; flow of secrets to sinks | gitleaks / trufflehog (redact output) |
| Functional correctness of a security routine | Pre/postconditions and loop invariants (Hoare-style) | Dafny, Why3, Nagini, Prusti, OpenJML |

---

## 3. Construct the argument

For manual reasoning, use this structure. It is what makes an argument checkable.

```
Property:     <formal statement>
Scope:        <entry points / files / functions covered>
Assumptions:  A-003, A-011   (see assumptions.md)
Method:       dominance | taint | inductive invariant | case analysis | SMT | ...
Obligations:
  O1. <claim> — evidence: path/to/file.py:42-57
  O2. <claim> — evidence: ...
  ...
Coverage:     every entry point in scope is listed in O1..On (state how you enumerated them)
Conclusion:   PROVED | ARGUED | REFUTED | UNKNOWN
```

Enumerating entry points is the step most often skipped. State how you found them all (router table, decorator grep, framework conventions) so the reader can check completeness.

For tool-backed reasoning, save the model, query, or harness to `proofs/SR-###.<ext>`, along with the command, tool version, and raw result.

---

## 4. Verdicts and their evidence bar

| Verdict | Meaning | Minimum evidence |
|---|---|---|
| `PROVED` | A qualifying prover (§4.1) established the property of a model, and the model is tied to the code | All of the §4.2 checklist |
| `ARGUED` | Rigorous proof by reasoning, possibly with tool support, but no qualifying prover | Full obligation list with a citation for each, coverage statement, listed assumptions, a `Tool support:` line (what scripts, queries, or tests were used and what they do and do not establish). Must survive the self-refutation pass (§5) |
| `REFUTED` | Requirement is violated | Concrete counterexample (§6), shown feasible, plus a remediation ticket |
| `UNKNOWN` | Could not decide | What blocks a decision (missing code, dynamic dispatch, external service, tool timeout), plus a ticket of type `investigate` |

Never report `PROVED` unless every item in §4.2 holds. When in doubt, report `ARGUED`. Never report `REFUTED` on a path you haven't shown to be reachable.

### 4.1 What counts as a qualifying prover

A qualifying prover is a tool whose "no violation" answer is a **guarantee over the whole model**, not a failure to find a counterexample.

| Qualifies | Why |
|---|---|
| SMT/SAT solver returning `unsat` on `assumptions ∧ ¬property` (Z3, cvc5, etc.) | Decision procedure; `unsat` covers all inputs in the encoded theory |
| Model checker that exhausts the state space (TLC, Alloy within a scope proven sufficient, P, NuSMV) | Exhaustive over the model's states |
| Bounded model checker **with its completeness conditions discharged** (CBMC/Kani with unwinding assertions passing, loop and recursion bounds proven, not guessed) | Bound is shown to cover all executions |
| Deductive verifier or proof assistant that checked the proof (Dafny, Why3, Prusti, Nagini, Coq, Lean, Isabelle) | Mechanically checked proof |

| Does **not** qualify (verdict stays `ARGUED`) | Why |
|---|---|
| AST walks, grep sweeps, import graphs, call-site enumerations | Show where something occurs, not that a property holds on every path |
| Unit tests, property tests, fuzzing, brute-force over sampled inputs | Sampling; absence of a failure proves nothing |
| CodeQL, Semgrep, linters, type checkers | Report findings; "no alerts" is not a proof, because they are unsound by design. Valid as `Tool support` |
| A script that re-implements the check in plain code and prints OK | Same reasoning as the code under review, so it can share its blind spots |
| Bounded checks whose bound is a guess | Violations beyond the bound are invisible |

Enumeration scripts and static queries are still worth running. They make an `ARGUED` verdict's coverage claim checkable. They just can't carry a `PROVED`.

### 4.2 `PROVED` checklist (all required)

1. **Qualifying prover** from §4.1, with tool name and exact version recorded.
2. **Artifact** in `proofs/` (model, SMT-LIB, spec, or annotated source) and the **exact command** that re-runs it, plus the raw output. The result must read as a proof (`unsat`, `No error has been found`, `Verified`, unwinding assertions passed), not just exit code 0.
3. **Positive control:** a deliberately broken variant of the model (the counterexample from a known flaw, or a one-line mutation that violates the property) that the same tool run **rejects**. This shows the encoding isn't vacuous and the tool can see the violation. Save it as `proofs/SR-###.mutant.*` with its output.
4. **Model fidelity:** every element of the model is traced to `path:line` in the code, and fidelity is registered as an assumption (`A-###`, rated realistic / questionable / unrealistic). A hand-translated model proves the property **of the model**; say so in the verdict: `PROVED (of model proofs/SR-###.ext)`. If any model element is not traced to code, the verdict is `ARGUED`.
5. **Scope:** the model covers every entry point in the requirement's coverage statement. Anything out of the model is listed as out of scope in the verdict.
6. **Assumptions:** every assumption the encoding makes is an `A-###` entry, with none left in prose.
7. **Self-refutation pass** (§5) completed, with the result recorded.

If the tool you need isn't installed, the verdict is capped at `ARGUED`. Name the tool that would upgrade it in the report, and don't install anything without the user's approval.

---

## 5. Self-refutation pass (checking the proof)

After writing an `ARGUED` or `PROVED` verdict, switch roles and try to break it:

- Is there an entry point the coverage statement missed? (alternate routers, admin endpoints, background jobs, GraphQL resolvers, websocket handlers, CLI flags, migrations)
- Does any obligation rely on an assumption not listed?
- Are there error paths, exceptions, retries, or early returns that skip the check?
- Does framework configuration (middleware order, `DEBUG`, feature flags, env-specific config) change the behaviour?
- Does the model in `proofs/` actually match the code, or an idealized version of it?

If the pass finds a gap, downgrade the verdict and record why.

---

## 6. Counterexamples

A counterexample is the formal equivalent of a security proof of concept. It must contain:

1. **Entry point:** how an attacker reaches it (route, method, auth state)
2. **Input:** concrete values, or a symbolic constraint plus one satisfying witness
3. **Trace:** an ordered list of `path:line` steps from the entry point to the violation
4. **Violated obligation:** which `O#` from the formal statement fails, and where
5. **Feasibility:** why no guard on the trace blocks it (cite the code you checked)

Optionally include a reproduction (failing unit test or local request) only if it runs entirely in a local sandbox with no real credentials or network targets.

---

## 7. Assumption register

`assumptions.md` lists every assumption once:

```
A-003  The ORM's .filter() always emits bound parameters.
       Basis: framework docs / vendored source path:line
       Realism: realistic | questionable | unrealistic
       Used by: SR-004, SR-009
       If false: SR-004 becomes REFUTED via raw string concatenation in models.py:88
```

Flag `questionable` and `unrealistic` assumptions in the final report. These are the assumptions that get forgotten and later become incidents.
