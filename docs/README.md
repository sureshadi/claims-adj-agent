# Documents

- `assignment_brief.pdf`: the Travel Insurance Claims Triage Agent assignment, covering the coverage table, the decision rules, the required tools and the deliverables.
- `design.md`: the design of the Claims Triage Agent, covering who does what (AI or code), the eight tools, the decision rules and the expected result for each test claim. Phase 1 (rules and tools) is built.
- `forms/claim_form_blank.pdf`: the blank SafeJourney claim submission form.
- `forms/claim_form_C-101.pdf` … `claim_form_C-111.pdf`: each test claim as the PDF form the customer filled in. They match `data/test_claims.json`; the ticks are drawn marks, so reading them needs a vision model. **Local only:** they show names, emails and phone numbers, so `.gitignore` keeps them out of git, like `data/`.
