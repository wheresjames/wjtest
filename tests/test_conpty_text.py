"""Windows' pseudo console (ConPTY) output as lines (run.record.ConPTYText): its screen painting,
cursor moves for blank lines and the next line's start, its title and clearing, from what a
Windows 11 VM's SSH server sent for `wjtest run` (fixtures/conpty-powershell.bin)."""

from pathlib import Path

import pytest

from wjtest.run.record import ConPTYSink, ConPTYText, strip

RAW = (Path(__file__).parent / "fixtures" / "conpty-powershell.bin").read_bytes()
# Write-Host "first"; Write-Host "`n==> Installing"; 1..60 | ... ("`nline N          gap" each tenth)
LINES = ["first", "", "==> Installing"]
for i in range(1, 61):
    LINES += ["", f"line {i}          gap"] if i % 10 == 0 else [f"line {i}"]
LINES += ["", "Good to know", "end"]
SHORT = (b"\x1b[?9001h\x1b[?25l\x1b[2J\x1b[m\x1b[H\x1b]0;Administrator: C:\\WINDOWS\\system32\\conhost.exe\x07\x1b[?25h"
         b"hash (X)\x1b[?25l\x1b[3;1H==> Installing\r\n\x1b[?25hout1\x1b[?25l\x1b[6;1HGood to know\r\nend\r\n\x1b[?9001l")


def lines(raw: bytes, step: int) -> str:
    t = ConPTYText(40)
    out = b"".join(t.feed(raw[i:i + step]) for i in range(0, len(raw), step)) + t.last()
    return strip(out).decode()


@pytest.mark.parametrize("step", [1, 2, 3, 7, 64, 100000])
def test_the_lines_as_powershell_wrote_them_however_the_reads_cut_it(step):
    assert lines(RAW, step) == "\n".join(LINES) + "\n"
    assert lines(SHORT, step) == "hash (X)\n\n==> Installing\nout1\n\nGood to know\nend\n"


def test_moves_along_a_row_are_spaces_and_the_screen_is_never_cleared_here():
    t = ConPTYText(40)
    out = t.feed(b"\x1b[2Ja\x1b[4Cb\x1b[2;5Hc\x1b[31mred\x1b[m") + t.flush()
    assert out == b"a    b\r\n    c\x1b[31mred\x1b[m"


def test_the_sink_passes_the_last_line_breaks_on_when_the_command_ends():
    got = []

    class Sink:
        def write(self, data, final=False):
            got.append(data)
    s = ConPTYSink(Sink(), rows=40)
    s.write(b"end\r\n\r")
    assert b"".join(got) == b"end"
    s.end()
    assert strip(b"".join(got)) == b"end\n"
