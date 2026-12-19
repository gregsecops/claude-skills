# Formal Reasoning Method

How the verifier decides whether code meets a security requirement, and how much evidence each verdict needs.

The principles come from industrial practice (Cook, *Formal Reasoning About the Security of Amazon Web Services*, CAV 2018):

- **Search vs. check.** Finding a proof is heuristic; checking one should be mechanical. Every verdict must be written so a second reader can re-check it step by step without redoing the search.
- **Track assumptions.** Proofs quietly assume things (the framework escapes output, the ORM parameterizes, the clock is monotonic, the config is the one in the repo). Unlisted assumptions turn into vulnerabilities later. Every one gets an `A-###` ID.
- **No false findings.** Tools and reviewers that report infeasible bugs get ignored. A `REFUTED` verdict needs a feasible counterexample, reachable from a real entry point.
- **Fixes, not findings.** A refutation is only finished when it states what condition a fix must establish.
- **Continuous.** Leave machine-checkable artifacts in `proofs/` with the exact command to re-run them, so the proof can be repeated on every change.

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

Use the cheapest technique that can decide the property. Tool-backed techniques are only used at `deep` depth, or when the tool is already installed.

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
| `PROVED` | Machine-checked within stated assumptions | Artifact in `proofs/`, a reproducible command, the tool's output, and a statement that the model matches the code (cite where) |
| `ARGUED` | Rigorous manual proof, not machine-checked | Full obligation list with a citation for each, coverage statement, listed assumptions. Must survive the self-refutation pass (§5) |
| `REFUTED` | Requirement is violated | Concrete counterexample (§6), shown feasible, plus a remediation ticket |
| `UNKNOWN` | Could not decide | What blocks a decision (missing code, dynamic dispatch, external service, tool timeout), plus a ticket of type `investigate` |

Never upgrade `ARGUED` to `PROVED` without a machine-checked artifact. Never report `REFUTED` on a path you haven't shown to be reachable.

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
