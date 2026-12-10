"""The report's PDF, printed from its HTML by whatever this computer has, best first:

1. WeasyPrint as a Python module (pip install wjtest[pdf]): paged media done properly (page
   numbers, running titles);
2. the weasyprint command (a distribution's package);
3. a Chromium-family browser, headless (--print-to-pdf): Chromium, Chrome, Edge, Brave.

None: no PDF, and why (engines()). WJTEST_PDF names one ("weasyprint", "chromium", or a
browser's path) or "none" to skip it.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

BROWSERS = ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable", "chrome", "microsoft-edge",
            "microsoft-edge-stable", "brave-browser", "msedge")
MAC_BROWSERS = ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                "/Applications/Chromium.app/Contents/MacOS/Chromium",
                "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge")


def windows_browsers() -> list[str]:
    """Windows: where Edge (on every Windows 10 and 11) and Chrome are installed; neither is on
    PATH there."""
    env = os.environ
    roots = [env.get("ProgramFiles(x86)", r"C:\Program Files (x86)"), env.get("ProgramFiles", r"C:\Program Files"),
             env.get("LOCALAPPDATA", "")]
    rel = (("Microsoft", "Edge", "Application", "msedge.exe"), ("Google", "Chrome", "Application", "chrome.exe"))
    return [os.path.join(r, *x) for x in rel for r in roots if r]


def _weasy_module() -> bool:
    try:
        import weasyprint  # noqa: F401
        return True
    except Exception:  # noqa: BLE001 - missing, or its system libraries are
        return False


def _browser() -> str | None:
    for b in BROWSERS:
        p = shutil.which(b)
        if p:
            return p
    extra = windows_browsers() if sys.platform == "win32" else MAC_BROWSERS
    return next((p for p in extra if os.path.exists(p)), None)


def engines() -> list[tuple[str, str]]:
    """The engines here, best first: [(kind, how)]."""
    out = []
    if _weasy_module():
        out.append(("weasyprint", "module"))
    if shutil.which("weasyprint"):
        out.append(("weasyprint", shutil.which("weasyprint")))
    b = _browser()
    if b:
        out.append(("chromium", b))
    return out


def choose() -> tuple[str, str] | None:
    want = os.environ.get("WJTEST_PDF", "").strip()
    if want.lower() == "none":
        return None
    found = engines()
    if want:
        if os.path.exists(want):
            return ("chromium", want)
        return next((x for x in found if x[0] == want.lower()), None)
    return found[0] if found else None


def make(html_file: Path, pdf_file: Path, timeout: float = 180) -> str:
    """Prints html_file to pdf_file; the engine used. Raises RuntimeError when none can."""
    engine = choose()
    if not engine:
        raise RuntimeError("no PDF engine here (pip install wjtest[pdf], or the weasyprint package, or a Chromium "
                           "browser: Chrome, Chromium or Microsoft Edge)")
    kind, how = engine
    tmp = pdf_file.with_suffix(".pdf.tmp")
    tmp.unlink(missing_ok=True)
    if kind == "weasyprint" and how == "module":
        import logging

        import weasyprint
        logging.getLogger("weasyprint").setLevel(logging.ERROR)
        logging.getLogger("fontTools").setLevel(logging.ERROR)
        weasyprint.HTML(filename=str(html_file), base_url=str(html_file.parent)).write_pdf(str(tmp))
    elif kind == "weasyprint":
        r = subprocess.run([how, "--quiet", str(html_file), str(tmp)], capture_output=True, text=True, timeout=timeout)
        if r.returncode != 0:
            raise RuntimeError(f"weasyprint: {(r.stderr or r.stdout).strip()[-400:]}")
    else:
        with tempfile.TemporaryDirectory(prefix="wjtest-pdf-") as profile:
            args = [how, "--headless", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
                    f"--user-data-dir={profile}", "--no-pdf-header-footer", "--hide-scrollbars",
                    f"--print-to-pdf={tmp}", html_file.resolve().as_uri()]
            if hasattr(os, "geteuid") and os.geteuid() == 0:
                args.insert(1, "--no-sandbox")              # root: Chromium won't start sandboxed
            r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
            if not tmp.exists() or tmp.stat().st_size == 0:
                raise RuntimeError(f"{Path(how).name}: {(r.stderr or r.stdout).strip()[-400:] or 'no PDF written'}")
    if not tmp.exists() or tmp.stat().st_size == 0:
        raise RuntimeError(f"{kind}: no PDF written")
    os.replace(tmp, pdf_file)
    return f"{kind}" + (f" ({Path(how).name})" if how != "module" else "")
