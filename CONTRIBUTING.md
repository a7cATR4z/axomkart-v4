# Contributing to AxomKart V4

Thanks for your interest in improving AxomKart. The public repository is a source snapshot for review and testing; it is not a claim of production readiness, GST filing readiness, or validated operational parity.

## Before opening a pull request

1. Open an issue or discussion for substantial changes.
2. Keep changes focused and explain the user problem they solve.
3. Include tests and update documentation where appropriate.
4. Disclose third-party material, generated assets, and material use of AI coding tools.
5. Do not include real customer, supplier, employee, GST, bank, credential, or shop transaction data. Use synthetic examples only.

## Contributor agreement

The project may require acceptance of [CLA.md](CLA.md) before accepting a contribution. The CLA is a proposed draft and must be legally reviewed and formally adopted before it is used. A pull request alone does not establish that the project has obtained commercial relicensing rights.

## Engineering guardrails

AxomKart handles retail transactions, inventory, tax calculations, and accounting records. Changes in these areas require particular care.

- Do not change the frozen schema, migration history, or schema hash without explicit maintainer/owner approval and a documented migration plan.
- Do not change accepted financial rules, rounding, GST treatment, stock costing, posting, payment allocation, or transaction atomicity as an incidental refactor.
- Keep monetary calculations in integer paise and preserve the established quantity precision and backend-authoritative calculations.
- Preserve double-entry integrity, immutable posted records, idempotency, and auditability.
- Do not weaken role checks, PIN/session handling, approval requirements, or backup/recovery safeguards.
- Do not claim GST portal filing readiness or hardware compatibility without reproducible verification.

## Tests and evidence

Run the relevant frontend and backend tests for your change. In the pull request, include:

- What changed and why.
- Files/modules affected.
- Commands run and their exact results.
- Any skipped tests and the reason.
- Screenshots for user-interface changes, clearly identifying synthetic or illustrative data.
- Any migration, compatibility, security, or operational implications.

Do not report tests as passing unless they were actually run against the submitted commit.

## AI-assisted contributions

If AI tools materially generated or transformed code, tests, documentation, or visual assets, disclose:

- The tool(s) used, if known.
- Which files or portions were materially AI-assisted.
- What human review and testing were performed.
- Any uncertainty about provenance or third-party source material.

AI assistance does not remove the contributor's responsibility to verify rights, correctness, security, and maintainability.

## Pull-request checklist

- [ ] The change is scoped and explained.
- [ ] No secrets or real personal/business data are included.
- [ ] Relevant tests were run and results are reported accurately.
- [ ] Financial, GST, stock, and access-control implications are explained.
- [ ] Schema/migration changes have explicit approval.
- [ ] Third-party and AI-assisted material is disclosed.
- [ ] UI screenshots use synthetic data and are labelled accurately.
