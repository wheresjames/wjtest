# wjtest

## Comments and docs

- Comments, docstrings and `docs/` describe how wjtest works today and why: no history of past
  bugs, fixes or earlier behaviour ("it used to…", "(it was shown twice)", "was /tb before v1").
- A fixed bug is explained briefly in `CHANGES.md` (or the issue tracker), not in the code.
- A workaround for a bug that still exists in an OS, tool or library stays, with a comment
  saying what it works around.
- Tests are named and described by the behaviour they guarantee, not by the bug they caught.
- Avoid using you/your/I and casual kind of language in documents, comments, and UI.  Use
  precise, technical, and professional language.

## UI text

- The users know wjtest: the UI carries no explanations of how it works, no notes on how a list
  is sorted, and no "how to get started" lines.
- Text that stays on screen says something about the current state each time it is read: a
  count, a reason, what an option does to this machine.
- What matters once but matters a lot (security, data loss, a cost) goes in an ⓘ (`infoTip`) or
  ⚠ (`warnTip`) popover beside the control it concerns.
- No command lines in the UI, except a step that can only be done in a terminal (a line to paste
  into a VM); commands for a terminal are offered by a "Copy command" menu item.
- An empty state is a few words and the button that fills it.
