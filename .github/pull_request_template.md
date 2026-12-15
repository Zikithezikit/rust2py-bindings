## What changes

<!-- What a user of the tool will notice, and why. Link the issue: Closes #... -->

## How it was checked

<!-- Commands you ran and what they showed. Say what you did not check. -->

- [ ] `scripts/check.sh` passes on every commit (`git rebase --exec scripts/check.sh dev`)
- [ ] `uv run pytest -m crates` passes, if generated code changed
- [ ] New behavior has a test, and no test was loosened
- [ ] `CHANGELOG.md` has a line under Unreleased, if users will notice
- [ ] No new dependency, or the reason for it is above
