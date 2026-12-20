"""ui/app/termtext.js: a log as a terminal shows it (run under node, when it's there)."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

JS = Path(__file__).resolve().parents[1] / "src" / "wjtest" / "ui" / "app" / "termtext.js"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(not NODE, reason="node isn't installed")


def shown(*chunks: str) -> str:
    """The text after these chunks, fed one by one."""
    script = (f"import {{ TermText }} from {json.dumps(JS.as_uri())};\n"
              "const t = new TermText();\n"
              f"for (const c of {json.dumps(list(chunks))}) t.feed(c);\n"
              "process.stdout.write(t.text());\n")
    r = subprocess.run([NODE, "--input-type=module", "-e", script], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return r.stdout


def test_a_carriage_return_overwrites_the_line():
    assert shown("Downloading 10%\rDownloading 55%\rDownloading 100%\r\ndone\r\n") == "Downloading 100%\ndone\n"
    assert shown("abcdef\rxy\n") == "xycdef\n"                         # only what's written over goes
    assert shown("line one\r", "\nline two\n") == "line one\nline two\n"     # \r\n split between chunks


def test_a_status_block_redrawn_in_place_shows_its_last_state():
    """Gradle's rich console: the block below the log, redrawn by moving the cursor up."""
    up2 = "\x1b[2A"
    out = shown("> Task :app:compile\n",
                "<===> 10% EXECUTING [1s]\x1b[K\n> IDLE\x1b[K\n",
                up2 + "<===> 50% EXECUTING [2s]\x1b[K\n> :app:dex\x1b[K\n",
                up2 + "\x1b[2K> Task :app:test\n\x1b[2K<===> 90% EXECUTING [3s]\n\x1b[2K> IDLE\n")
    assert out == "> Task :app:compile\n> Task :app:test\n<===> 90% EXECUTING [3s]\n> IDLE\n"


def test_colours_titles_and_sequences_split_between_chunks_are_dropped():
    assert shown("\x1b[1;31mFAILED\x1b[0m: x\n") == "FAILED: x\n"
    assert shown("\x1b]0;a title\x07ok\n") == "ok\n"
    assert shown("half \x1b[", "32mgreen\x1b", "[0m done\n") == "half green done\n"


def test_erase_and_cursor_columns():
    assert shown("12345\x1b[3G\x1b[Kxy\n") == "12xy\n"                 # to column 3, rest of the line erased
    assert shown("12345\x1b[2Dab\n") == "123ab\n"                      # two left
    assert shown("old\nlines\x1b[2J\x1b[Hnew\n") == "new\n"           # the screen cleared
    assert shown("a\tb\n") == "a       b\n"
