## Summary

<!-- Describe what this PR changes and why. -->

## Verification

- [ ] `make lint`
- [ ] `uv run --frozen pyright`
- [ ] Relevant unit / integration tests pass

## UI Review Checklist (`apps/web`)

Check every item when this PR touches `apps/web` (see `docs/ui-guidelines.md` §14):

- [ ] Uses tokens only; no literal colors or sizes (UI-IMP-01).
- [ ] Status communicated with icon + text, not color alone (UI-COL-04).
- [ ] Loading, empty, error, insufficient-data and no-permission states designed (§7).
- [ ] Filters, tabs and selection reflected in the URL (UI-LAY-09).
- [ ] Works with the keyboard and has visible focus (UI-A11Y-02, UI-A11Y-03).
- [ ] Reviewed in light and dark mode, and at 1024 px width.
- [ ] IDs and SQL in mono with copy (UI-TXT-05).
- [ ] Agent content labeled and with linked evidence (UI-AI-01, P5).
- [ ] New component added to `/ui`.
