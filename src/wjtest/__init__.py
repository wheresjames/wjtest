"""wjtest: run and check desktop applications on other desktops."""

from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent


def _project_version() -> str:
    """The version, from PROJECT.txt, its one source: the checkout's (here two levels up, also
    for an editable install), or the copy a wheel carries in the package (pyproject.toml). Its
    lines are "key  value"; "0+unknown" when neither is there."""
    for f in (PACKAGE_DIR.parent.parent / "PROJECT.txt", PACKAGE_DIR / "PROJECT.txt"):
        try:
            text = f.read_text(encoding="utf-8")
        except OSError:
            continue
        for line in text.splitlines():
            key, _, value = line.strip().partition(" ")
            if key == "version" and value.strip():
                return value.strip()
    return "0+unknown"


__version__ = _project_version()
RECIPES = PACKAGE_DIR / "recipes"
AGENT = PACKAGE_DIR / "agent"
