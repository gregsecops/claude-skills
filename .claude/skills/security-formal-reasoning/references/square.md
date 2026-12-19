# SQUARE, adapted for a codebase with no stakeholders

SQUARE (Security Quality Requirements Engineering) is the SEI's nine-step process for building security requirements into the early stages of the lifecycle (https://www.sei.cmu.edu/library/security-quality-requirements-engineering-square/). It assumes workshops with stakeholders. This skill runs it against a repository, so an agent infers what stakeholders would have said from code, docs, config, and deployment files.

**Sources.**
- The step table follows CMU/SEI-2008-TN-006, *Incorporating SQUARE into Standard Life-Cycle Models*, read from an HTML mirror: https://www.readkong.com/page/incorporating-security-quality-requirements-engineering-8591889
- The original method is CMU/SEI-2005-TR-009 (Mead, Hough, Stehney). It was not readable when this file was written.
- The principles in "What counts as a requirement" and "Implicit requirements" come from N. Mead, *Security Requirements Engineering* (SEI, Aug. 2006, DM-0001120), supplied by the user. That overview doesn't list the nine steps.
- Everything in the **Agent adaptation** column is this skill's own design, not SQUARE.

---

## The nine steps

| # | SQUARE step | SQUARE output | Agent adaptation | Writes to `01-requirements.md` |
|---|---|---|---|---|
| 1 | Agree on definitions | Agreed definitions | Build a glossary from the README, docs, and identifiers (user, tenant, admin, session, PII, token). Anchor terms to NIST/CWE definitions where they exist | `## 1. Definitions` |
| 2 | Identify assets and security goals | Assets and goals | Find assets in data models, schemas, secrets, and external APIs. Find goals in docs, `SECURITY.md`, licenses, compliance hints (HIPAA, PCI, GDPR, SOC 2), and code comments | `## 2. Assets and goals` (`G-##`) |
| 3 | Develop artifacts | Scenarios, misuse cases, models | Data-flow diagram with trust boundaries (Mermaid); entry-point inventory; at least one misuse case per entry point that crosses a trust boundary; attack trees for top assets | `## 3. Artifacts` (`MC-##`) |
| 4 | Perform risk assessment | Likelihood and impact of threats | The SQUARE-retained NIST SP 800-30 steps: threat identification, vulnerability identification, control analysis (controls already in the code), likelihood, impact, risk. Use the scales below | `## 4. Risk register` (`R-##`) |
| 5 | Select elicitation techniques | Chosen techniques + rationale | Choose from techniques that need no live people: document review, checklists (OWASP ASVS, CWE Top 25), model-based analysis of the step 3 artifacts, misuse cases, reusable requirement catalogues. Record which and why | `## 5. Elicitation method` |
| 6 | Elicit security requirements | Initial requirements | Explicit: stated in docs, comments, config, tests, or security-specific code. Implicit: implied by an asset–threat pair, a misuse case, a framework convention, or a regulation the data triggers. Write "what", not "how" | `## 6. Requirements` (`SR-###`) |
| 7 | Categorize requirements | Categorized requirements | SQUARE's minimum matrix: essential / non-essential × system level / software level / architectural constraint. Mechanisms go under architectural constraint and are traced back to the requirement they serve | `category` field |
| 8 | Prioritize requirements | Prioritized requirements | Triage by step 4 risk. Use pairwise AHP when several requirements are close. Keep the rationale | `priority` field |
| 9 | Inspect requirements | Verified, accurate requirement set + decision log | An independent pass (fresh subagent or explicit role switch) checks every requirement against the inspection checklist below. Log rejections and edits | `## 9. Inspection log` |

SQUARE says requirements should be categorized, prioritized, and inspected *before* architecture decisions. In an existing codebase the architecture already exists, so expect many candidate requirements to come out as architectural constraints. Step 7 is where you recover the requirement underneath each one.

---

## What counts as a requirement

SQUARE warns that elicitation tends to produce **implementations or architectural constraints instead of requirements**. A requirement says *what* must be true, not *how* to make it true.

| Not a requirement (mechanism) | Requirement (property) |
|---|---|
| Use bcrypt with cost 12 | An attacker who obtains the credential store cannot recover any user's password in under N GPU-years |
| Put JWT in an HttpOnly cookie | Script running in the page origin cannot read the session credential |
| Use parameterized queries | No user-controlled input can alter the structure of a database query |
| Add rate limiting to /login | An unauthenticated client cannot make more than N password guesses per account per hour |

Keep the mechanism: record it as an architectural constraint linked to the requirement it serves. The verifier uses it as evidence.

Mead's overview makes the same point: generic lists of features such as password protection or firewalls "are, in fact, not security requirements at all but rather implementation mechanisms intended to satisfy unstated requirements, such as authenticated access". The unstated requirement is what you write down.

**Don't write blanket negative requirements.** Mead notes that "The system shall not allow successful attacks" is usually not feasible, because the only way to validate it is to apply formal methods to the entire system. Instead:
1. Identify the **essential services and assets** that must be protected, using operational usage scenarios to find them.
2. Write a requirement per asset or service, scoped so it can be decided (a specific property over specific paths).
3. Validate that the mechanisms protecting them (access control, security levels, backups, replication, policy) are implemented and enforced, and that the system handles each threat in the threat model.

If a requirement can only be checked by reasoning about the whole system at once, split it until each piece has a bounded scope.

---

## Requirement record

```
### SR-012: Tenant isolation on document reads
Statement:   A user can read a document only if the document belongs to one of the user's tenants.
Source:      implicit. Multi-tenant schema (models/document.py:14 tenant_id) + misuse case MC-04
             | explicit. docs/architecture.md:88 "tenants are strictly isolated"
Traces to:   G-02, R-05, MC-04
Category:    essential / software level
Priority:    P0 (R-05 risk = high)
Acceptance:  For every code path that returns Document content to a caller, the document's tenant_id ∈ caller's tenant set is checked first.
Constraints: (mechanisms seen) TenantScopedQuerySet in db/scoping.py:20
Verifiable:  in-code
```

`Verifiable` is either `in-code` (decidable from repo contents) or `out-of-code` (depends on runtime ops, people, or infrastructure not in the repo). Only `in-code` requirements go to the verifier.

---

## Risk scales (step 4)

| Likelihood | Meaning |
|---|---|
| High | Reachable unauthenticated, or by any authenticated user, with public knowledge |
| Medium | Needs a specific role, prior foothold, or non-default config |
| Low | Needs insider access, physical access, or chained unlikely conditions |

| Impact | Meaning |
|---|---|
| High | Loss of confidentiality/integrity of credentials, keys, or many users' sensitive data; code execution; privilege escalation to admin |
| Medium | One user's data, limited integrity loss, significant availability loss |
| Low | Information disclosure with little value, minor availability impact |

Risk = the higher of the two if either is High and the other is at least Medium; otherwise the lower. Priority: High risk → P0/P1, Medium → P2, Low → P3.

---

## Inspection checklist (step 9)

SQUARE asks for requirements that are accurate, consistent, and verifiable. It names Fagan inspection or peer review, but gives no checklist. This list adds the ISO/IEC/IEEE 29148 qualities (general practice, not from SQUARE):

- [ ] **Unambiguous:** one reading only; terms are in the step 1 glossary
- [ ] **Verifiable:** the acceptance condition can be decided true or false
- [ ] **Implementation-free:** states a property; mechanisms are in Constraints
- [ ] **Consistent:** doesn't contradict another SR or a goal
- [ ] **Traceable:** links to at least one goal, risk, or misuse case; explicit ones cite a source
- [ ] **Necessary:** removing it would leave a risk from step 4 unaddressed
- [ ] **Complete set:** every High risk and every asset crossing a trust boundary is covered by at least one SR (check with a risk × requirement matrix)

---

## Implicit requirements: where to look

Most real-world gaps are implicit requirements nobody wrote down. Mead identifies two sources of them:

- **Users' implicit assumptions.** Users expect software to be secure and are surprised when it isn't; those expectations are rarely recorded and get overlooked in favor of features. Translate them into requirements (for example, "my data isn't visible to other customers" becomes tenant isolation). Requirements work usually covers what the system should do and neglects what it should *not* do.
- **The attacker's perspective.** An attacker isn't interested in features except as avenues of attack, and looks for defects and conditions outside the norm. Use misuse and abuse cases, attack trees, threat modeling, and attack patterns (e.g. CAPEC) to find requirements the functional view misses.

SQUARE and the surrounding practice are iterative: revisit requirements when the code, deployment, or threats change. Re-run the review after security-relevant changes.

Places to look:

- **Data:** each sensitive field implies confidentiality at rest, in transit, in logs, in error messages, and in backups
- **Identity model:** roles, tenants, or ownership columns imply authorization requirements on every read and write path
- **Framework defaults:** CSRF, auto-escaping, and secure cookie flags, which imply that nobody disabled them
- **Regulation:** health data triggers HIPAA, card data PCI DSS, EU personal data GDPR. Privacy-specific elicitation follows P-SQUARE (CMU/SEI-2010-TN-022)
- **Supply chain:** CI workflows, lockfiles, and install scripts imply integrity requirements on what gets built and deployed
- **Agent and LLM features:** model output reaching tools, shells, or queries implies prompt-injection and output-handling requirements
