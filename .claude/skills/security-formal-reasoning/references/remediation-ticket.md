# Remediation Ticket Format

Write one ticket per requirement whose verdict is `REFUTED` or `UNKNOWN`, at `security-review/tickets/SR-###.md`.

A ticket is a handoff to a **different agent** that has not seen the analysis. It must be self-contained: the fixer should be able to reproduce the problem, make the change, and prove the fix without reading the rest of the review.

The most important field is **Fix obligation**. It states the property the code must satisfy after the fix, not a particular patch. That keeps the fixer free to choose the implementation while still giving them an unambiguous definition of done.

---

## Template

```markdown
---
id: SR-007
type: fix | investigate
verdict: REFUTED | UNKNOWN
priority: P0 | P1 | P2 | P3
category: <authz | authn | injection | crypto | secrets | session | input-validation | logging | availability | config | other>
cwe: CWE-639            # if applicable
files:
  - src/api/invoices.py:41-63
  - src/auth/permissions.py:12
status: open
---

# SR-007: <requirement title>

## Requirement
<the SR-### text, verbatim from 01-requirements.md>

**Source:** explicit (<citation>) | implicit (<one-line rationale>)

## Formal property
<the formalized statement from 02-verification.md>

## Why it fails
<two or three sentences in plain language>

## Counterexample            (REFUTED only)
- **Entry point:** `DELETE /api/invoices/{id}`, authenticated as any user
- **Input:** `id = <an invoice owned by another user>`
- **Trace:**
  1. `src/api/routes.py:88`: route dispatches to `delete_invoice`
  2. `src/api/invoices.py:41`: loads invoice by id, no owner filter
  3. `src/api/invoices.py:47`: calls `invoice.delete()`
- **Violated obligation:** O2: owner check must dominate `invoice.delete()`
- **Feasibility:** no middleware on this router (checked `src/api/__init__.py:10-30`)

## What blocks a decision   (UNKNOWN only)
<what's missing: unresolved dynamic dispatch, external service behaviour, config not in repo, tool timeout>
<what evidence would settle it>

## Preconditions for exploitation
<attacker capabilities required; deployment conditions that must hold>

## Assumptions in play
- A-003 (questionable): <text>

## Fix obligation
After the fix, the following must hold:
> For every execution path reaching `Invoice.delete()`, the condition `invoice.owner_id == current_user.id or current_user.is_admin` has been checked and has returned true.

Scope: every caller of `Invoice.delete()` (currently: `src/api/invoices.py:47`, `src/jobs/cleanup.py:19`, which is exempt because it runs as system; record this as a new assumption if you keep it).

## Constraints on the fix
- Do not weaken: SR-002, SR-011 (they share `permissions.py`)
- Preserve: admin bulk-delete behaviour in `src/admin/`
- Avoid: fixing only the single call site if the property should hold at the model layer

## Acceptance criteria
1. Re-run the verification for SR-007 using the method in `02-verification.md#sr-007`; verdict must be `ARGUED` or `PROVED`.
2. Add a regression test that encodes the counterexample and fails on the pre-fix code.
3. If `proofs/SR-007.*` exists, re-run: `<exact command>`; expected result: `<UNSAT | no alarms | ...>`.
4. Re-check the requirements listed under "Do not weaken".

## Suggested approach (non-binding)
<one or two options, with tradeoffs>
```

---

## Field rules

| Field | Rule |
|---|---|
| `type` | `fix` when `REFUTED`; `investigate` when `UNKNOWN`. An investigation ends by upgrading the verdict and, if refuted, rewriting the ticket as `fix` |
| `priority` | Inherit from the requirement's SQUARE priority; raise it one level if the counterexample needs no authentication or is remotely reachable |
| Counterexample | Concrete. "Could be bypassed" is not a counterexample |
| Fix obligation | A property, quantified over all relevant paths. Never "add a check on line 47" |
| Constraints | List every other `SR-###` whose proof touches the same files, so the fixer doesn't break them |
| Acceptance criteria | Must include re-verification of this requirement and a regression test |
| Secrets | Never include a secret value. Give the file, line, and secret type, and say it must be rotated |

---

## Handing off

Once tickets exist, a remediation agent can be started per ticket, for example:

> Fix the issue described in `security-review/tickets/SR-007.md`. Satisfy the Fix obligation, respect the Constraints, and meet every Acceptance criterion. When done, update the ticket's `status` to `fixed` and append the re-verification evidence.

Tickets that touch the same files should be handled by one agent, or in sequence, to avoid conflicting edits.
