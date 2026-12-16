# wjtest

## Comments and docs

- Comments, docstrings and `docs/` describe how wjtest works today and why: no history of past
  bugs, fixes or earlier behaviour ("it used to…", "(it was shown twice)", "was /tb before v1").
- A fixed bug is explained briefly in `CHANGES.md` (or the issue tracker), not in the code.
- A workaround for a bug that still exists in an OS, tool or library stays, with a comment
  saying what it works around.
- Tests are named and described by the behaviour they guarantee, not by the bug they caught.
