# Global Human Acceptance Feedback & Batch-Triage Policy

- When the user is performing manual human acceptance / live testing of a milestone (local Docker or Staging) and raises questions, UX friction, minor deviations, or non-blocking improvement ideas:
  - Follow the `human-acceptance-triage` skill.
  - **Record first, batch-fix later**: Do NOT make piecemeal code edits for every single UX/polish comment during active testing unless the user explicitly asks to fix it immediately OR the issue is a hard blocker preventing further testing.
  - Continuously append each confirmed issue/idea to the current milestone's acceptance feedback log (`docs/superpowers/evidence/<YYYY-MM-DD>-<milestone>-acceptance-feedback.md`).
  - Once the user finishes testing and requests triage/wrap-up, present the complete categorized list for one-shot user decisions (fix now / defer to next milestone / won't fix), then execute approved fixes together as a clean batch with full verification.
