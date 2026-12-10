"""Markdown to HTML for a report's notes (a project's report.d/*.md, its own report.md): the
part of it reports use, with nothing passed through as HTML. Headings, paragraphs, lists
(nested by indent), tables, fenced and indented code, block quotes, rules; inline code, bold,
italic, links and images. `image(src)` turns an image's path into what the page shows (a
data: URL); links to anything but http(s), mailto and relative paths are dropped."""

from __future__ import annotations

import html
import re

_INLINE = re.compile(r"(`+)(.+?)\1|!\[([^\]]*)\]\(([^()\s]*(?:\([^()\s]*\)[^()\s]*)*)(?:\s+\"[^\"]*\")?\)|\[([^\]]+)\]\(([^()\s]*(?:\([^()\s]*\)[^()\s]*)*)(?:\s+\"[^\"]*\")?\)"
                     r"|\*\*(.+?)\*\*|__(.+?)__|(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?!\w)|(?<![\w_])_(?!\s)(.+?)(?<!\s)_(?![\w])")


def _safe_url(url: str) -> str:
    u = url.strip()
    if re.match(r"^(https?:|mailto:|#)", u, re.I) or not re.match(r"^[a-z][a-z0-9+.-]*:", u, re.I):
        return u
    return ""


def inline(text: str, image=None) -> str:
    out, at = [], 0
    for m in _INLINE.finditer(text):
        out.append(html.escape(text[at:m.start()]))
        at = m.end()
        if m.group(1):
            out.append(f"<code>{html.escape(m.group(2).strip())}</code>")
        elif m.group(4) is not None:
            src = image(m.group(4)) if image else _safe_url(m.group(4))
            out.append(f'<img src="{html.escape(src)}" alt="{html.escape(m.group(3))}">' if src else html.escape(m.group(3)))
        elif m.group(6) is not None:
            url = _safe_url(m.group(6))
            label = inline(m.group(5), image)
            out.append(f'<a href="{html.escape(url)}">{label}</a>' if url else label)
        elif m.group(7) or m.group(8):
            out.append(f"<strong>{inline(m.group(7) or m.group(8), image)}</strong>")
        else:
            out.append(f"<em>{inline(m.group(9) or m.group(10), image)}</em>")
    out.append(html.escape(text[at:]))
    return "".join(out)


def _cells(row: str) -> list[str]:
    row = row.strip()
    if row.startswith("|"):
        row = row[1:]
    if row.endswith("|") and not row.endswith("\\|"):
        row = row[:-1]
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", row)]


_LIST = re.compile(r"^(\s*)([-*+]|\d+[.)])\s+(.*)$")


def to_html(text: str, image=None, shift: int = 0) -> str:
    """`shift`: headings this many levels lower (a section's own # is its h3, say)."""
    lines = text.replace("\r\n", "\n").replace("\t", "    ").split("\n")
    out: list[str] = []
    i = 0

    def h(level: int) -> int:
        return min(6, level + shift)
    while i < len(lines):
        line = lines[i]
        s = line.strip()
        if not s:
            i += 1
            continue
        fence = re.match(r"^\s*(```|~~~)\s*([\w+-]*)", line)
        if fence:
            body = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith(fence.group(1)):
                body.append(lines[i])
                i += 1
            i += 1
            out.append(f"<pre><code>{html.escape(chr(10).join(body))}</code></pre>")
            continue
        m = re.match(r"^(#{1,6})\s+(.*?)\s*#*\s*$", s)
        if m:
            out.append(f"<h{h(len(m.group(1)))}>{inline(m.group(2), image)}</h{h(len(m.group(1)))}>")
            i += 1
            continue
        if re.match(r"^([-*_])(\s*\1){2,}$", s):
            out.append("<hr>")
            i += 1
            continue
        if s.startswith("|") and i + 1 < len(lines) and re.match(r"^\s*\|?\s*:?-{2,}", lines[i + 1]):
            head = _cells(s)
            aligns = ["right" if c.endswith(":") and not c.startswith(":") else "center" if c.startswith(":") and c.endswith(":")
                      else "" for c in _cells(lines[i + 1])]
            i += 2
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append(_cells(lines[i]))
                i += 1

            def td(tag, k, c, aligns=aligns):
                a = aligns[k] if k < len(aligns) else ""
                return f"<{tag}{f' style=text-align:{a}' if a else ''}>{inline(c, image)}</{tag}>"
            out.append("<table><thead><tr>" + "".join(td("th", k, c) for k, c in enumerate(head)) + "</tr></thead><tbody>"
                       + "".join("<tr>" + "".join(td("td", k, c) for k, c in enumerate(r)) + "</tr>" for r in rows)
                       + "</tbody></table>")
            continue
        if s.startswith(">"):
            body = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                body.append(re.sub(r"^\s*>\s?", "", lines[i]))
                i += 1
            out.append(f"<blockquote>{to_html(chr(10).join(body), image, shift)}</blockquote>")
            continue
        if _LIST.match(line):
            html_list, i = _list(lines, i, image)
            out.append(html_list)
            continue
        if line.startswith("    "):
            body = []
            while i < len(lines) and (lines[i].startswith("    ") or not lines[i].strip()):
                body.append(lines[i][4:])
                i += 1
            out.append(f"<pre><code>{html.escape(chr(10).join(body).rstrip())}</code></pre>")
            continue
        para = []
        while i < len(lines) and lines[i].strip() and not _starts_block(lines, i):
            para.append(lines[i].strip())
            i += 1
        out.append(f"<p>{inline(' '.join(para), image)}</p>")
    return "\n".join(out)


def _starts_block(lines: list[str], i: int) -> bool:
    s = lines[i].strip()
    return bool(re.match(r"^(#{1,6}\s|```|~~~|>|\|)", s) or _LIST.match(lines[i]) or re.match(r"^([-*_])(\s*\1){2,}$", s))


def _list(lines: list[str], i: int, image) -> tuple[str, int]:
    m = _LIST.match(lines[i])
    indent = len(m.group(1))
    ordered = m.group(2)[0].isdigit()
    items: list[str] = []
    while i < len(lines):
        m = _LIST.match(lines[i])
        if m and len(m.group(1)) == indent and m.group(2)[0].isdigit() != ordered:
            break                                # the other kind of list starts
        if not m or len(m.group(1)) != indent:
            if m and len(m.group(1)) > indent and items:
                sub, i = _list(lines, i, image)
                items[-1] += sub
                continue
            if lines[i].strip() and not m and lines[i].startswith(" " * (indent + 2)) and items:
                items[-1] += " " + inline(lines[i].strip(), image)
                i += 1
                continue
            break
        items.append(inline(m.group(3), image))
        i += 1
    tag = "ol" if ordered else "ul"
    return f"<{tag}>" + "".join(f"<li>{x}</li>" for x in items) + f"</{tag}>", i
