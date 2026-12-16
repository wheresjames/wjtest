"""The package's description on PyPI: README.md, its links into the repository (the docs, the
screenshots, LICENSE) made absolute at this version's tag on GitHub. PyPI shows the README on its
own, with no repository to resolve a relative link in; GitHub resolves them as they are, so the
README keeps them relative. Run by hatchling when it builds the packages ([tool.hatch.metadata.hooks.custom])."""

from __future__ import annotations

import re
from pathlib import Path

try:
    from hatchling.metadata.plugin.interface import MetadataHookInterface
except ImportError:                 # imported outside a build (the tests: absolute() alone)
    MetadataHookInterface = object

REPO = "https://github.com/wheresjames/wjtest"
RAW = "https://raw.githubusercontent.com/wheresjames/wjtest"
IMAGE = re.compile(r"\.(png|jpe?g|gif|svg|webp)$", re.IGNORECASE)
# A Markdown link's or image's target: ](target), not one with a scheme, an anchor or a site path.
TARGET = re.compile(r"\]\((?![a-zA-Z][a-zA-Z0-9+.-]*:|#|/)([^)\s]+)\)")


def absolute(text: str, ref: str) -> str:
    """Relative link targets as GitHub URLs at ref (a tag): images as raw files, the rest as
    GitHub's pages for them."""
    def at(m: re.Match) -> str:
        path = m.group(1).removeprefix("./")
        return f"]({RAW}/{ref}/{path})" if IMAGE.search(path.split("#")[0]) else f"]({REPO}/blob/{ref}/{path})"
    return TARGET.sub(at, text)


class ReadmeHook(MetadataHookInterface):
    def update(self, metadata: dict) -> None:
        root = Path(self.root)
        version = re.search(r"(?m)^version\s+(\S+)", (root / "PROJECT.txt").read_text(encoding="utf-8")).group(1)
        text = (root / "README.md").read_text(encoding="utf-8")
        metadata["readme"] = {"content-type": "text/markdown", "text": absolute(text, f"v{version}")}
