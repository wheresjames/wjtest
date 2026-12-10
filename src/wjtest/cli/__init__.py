"""The `wjtest` commands: the parser and dispatch (dispatch.py), and one module per group of
commands. main(): the `wjtest` command (pyproject's entry point, wjtest.cli:main, as installed
copies have it)."""


def main(argv: list[str] | None = None) -> int:
    from ..host import hostos
    from .dispatch import main as run
    hostos.hide_console_windows()          # Windows, run with no console: no window per command
    no_streams()
    try:
        return run(argv)
    except BrokenPipeError:
        # Its reader left (`wjtest doctor | head`): quietly, as other commands do. The null device
        # on stdout, so Python's own flush at exit doesn't fail again.
        import os
        import sys
        try:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        except (OSError, ValueError):
            pass
        return 1


def no_streams() -> None:
    """pythonw.exe (the Start menu's wjtest ui, the setup program's Open wjtest) gives Python
    no stdin, stdout or stderr: None, so the first message failed. The null device instead."""
    import os
    import sys
    for name, mode in (("stdin", "r"), ("stdout", "w"), ("stderr", "w")):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, mode, encoding="utf-8"))      # noqa: SIM115
