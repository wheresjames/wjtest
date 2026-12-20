"""Suggest from a repository's CI: a GitHub Actions workflow read as a
proposed recipe. Only read, never run; what can't be carried over (JavaScript actions, caches,
uploads) is left out with the reason, and the proposal is shown for editing.

YAML without a YAML library: the subset workflows are written in (block mappings and lists,
plain, quoted and block scalars, flow lists and maps on one line, comments). Anchors, tags and
multi-document files aren't read; a file using them gives what could be read.
"""

from __future__ import annotations

import json
import re

# ---- a YAML subset ------------------------------------------------------------------------------


class _Lines:
    def __init__(self, text: str):
        self.items: list[tuple[int, str]] = []
        for raw in text.replace("\r\n", "\n").replace("\t", "  ").split("\n"):
            self.items.append((len(raw) - len(raw.lstrip(" ")), raw.rstrip()))
        self.i = 0

    def peek(self) -> tuple[int, str] | None:
        while self.i < len(self.items):
            ind, line = self.items[self.i]
            s = line.strip()
            if s and not s.startswith("#") and s not in ("---", "..."):
                return ind, line
            self.i += 1
        return None


def _strip_comment(s: str) -> str:
    out, q = [], ""
    for i, c in enumerate(s):
        if q:
            if c == q:
                q = ""
        elif c in "'\"":
            q = c
        elif c == "#" and (i == 0 or s[i - 1] in " \t"):
            break
        out.append(c)
    return "".join(out).rstrip()


def _split_flow(s: str) -> list[str]:
    parts, depth, q, cur = [], 0, "", []
    for c in s:
        if q:
            cur.append(c)
            if c == q:
                q = ""
            continue
        if c in "'\"":
            q = c
        elif c in "[{":
            depth += 1
        elif c in "]}":
            depth -= 1
        elif c == "," and depth == 0:
            parts.append("".join(cur).strip())
            cur = []
            continue
        cur.append(c)
    if "".join(cur).strip():
        parts.append("".join(cur).strip())
    return parts


def _scalar(s: str):
    s = s.strip()
    if not s:
        return None
    if s[0] == "[" and s.endswith("]"):
        return [_scalar(x) for x in _split_flow(s[1:-1])]
    if s[0] == "{" and s.endswith("}"):
        out = {}
        for x in _split_flow(s[1:-1]):
            k, _, v = x.partition(":")
            out[str(_scalar(k))] = _scalar(v)
        return out
    if s[0] == '"' and s.endswith('"') and len(s) > 1:
        try:
            return json.loads(s)
        except ValueError:
            return s[1:-1]
    if s[0] == "'" and s.endswith("'") and len(s) > 1:
        return s[1:-1].replace("''", "'")
    low = s.lower()
    if low in ("true", "yes", "on"):
        return True if low != "on" else "on"
    if low in ("false", "no"):
        return False
    if low in ("null", "~"):
        return None
    if re.fullmatch(r"-?\d+", s):
        return int(s)
    return s


_KEY = re.compile(r"""^(?:"([^"]*)"|'([^']*)'|([^:#'"{\[][^:#]*?|[^:]+?))\s*:(?:\s+|$)(.*)$""")


def _is_key(s: str) -> bool:
    """`key: value` (not a scalar that has a colon in it)."""
    if not s or s[0] in "[{":
        return False
    if s[0] in "'\"":
        j = s.find(s[0], 1)
        return j > 0 and s[j + 1:].lstrip().startswith(":")
    return bool(_KEY.match(s))


def _block_scalar(L: _Lines, ind: int, style: str) -> str:
    lines, block_ind = [], None
    while L.i < len(L.items):
        i2, raw = L.items[L.i]
        if raw.strip() and i2 <= ind:
            break
        if raw.strip():
            block_ind = i2 if block_ind is None else min(block_ind, i2)
        lines.append(raw)
        L.i += 1
    block_ind = block_ind or 0
    text = [x[block_ind:] if x.strip() else "" for x in lines]
    while text and not text[-1]:
        text.pop()
    if style.startswith(">"):
        out, para = [], []
        for x in text:
            if x and not x.startswith(" "):
                para.append(x)
            else:
                if para:
                    out.append(" ".join(para))
                    para = []
                out.append(x)
        if para:
            out.append(" ".join(para))
        return "\n".join(out) + ("\n" if "-" not in style else "")
    return "\n".join(text) + ("\n" if "-" not in style else "")


def _value(L: _Lines, ind: int, rest: str):
    """A key's value: on its line, a block scalar, or the block under it."""
    rest = _strip_comment(rest)
    if rest[:1] in ("|", ">"):
        return _block_scalar(L, ind, rest)
    if rest:
        return _scalar(rest)
    nxt = L.peek()
    if nxt and (nxt[0] > ind or (nxt[0] == ind and nxt[1].strip().startswith("- "))):
        return _node(L, nxt[0])
    return None


def _node(L: _Lines, ind: int):
    first = L.peek()
    if not first:
        return None
    if first[1].strip().startswith("-"):
        out: list = []
        while (p := L.peek()) and p[0] == ind and p[1].strip().startswith("-"):
            body = p[1].strip()[1:]
            L.i += 1
            if not body.strip():
                nxt = L.peek()
                out.append(_node(L, nxt[0]) if nxt and nxt[0] > ind else None)
                continue
            sub_ind = ind + 1 + (len(body) - len(body.lstrip()))
            if _is_key(body.strip()):
                # "- key: value" and the keys under it: a mapping indented as its first key.
                L.items[L.i - 1] = (sub_ind, " " * sub_ind + body.strip())
                L.i -= 1
                out.append(_map(L, sub_ind))
            else:
                out.append(_scalar(_strip_comment(body)))
        return out
    return _map(L, ind)


def _map(L: _Lines, ind: int) -> dict:
    out: dict = {}
    while (p := L.peek()) and p[0] == ind and not p[1].strip().startswith("- "):
        m = _KEY.match(p[1].strip())
        L.i += 1
        if not m:
            continue
        key = m.group(1) if m.group(1) is not None else m.group(2) if m.group(2) is not None else m.group(3).strip()
        out[key] = _value(L, ind, m.group(4))
    return out


def loads(text: str):
    """A workflow file's content (the subset above)."""
    L = _Lines(text)
    p = L.peek()
    return _node(L, p[0]) if p else None


# ---- a workflow as a recipe -----------------------------------------------------------------------

def os_of(runner: str) -> str:
    r = str(runner).lower()
    return "windows" if "windows" in r else "macos" if "macos" in r or "mac" in r else "linux" if r else ""


# Actions that set up a tool: the toolset that does it (a version from `with`, when it says).
SETUP = {"actions/setup-node": ("node", "node-version"), "actions/setup-python": ("python", "python-version"),
         "actions/setup-go": ("go", "go-version"), "actions/setup-java": ("java", "java-version"),
         "dtolnay/rust-toolchain": ("rust", ""), "actions-rs/toolchain": ("rust", ""),
         "jurplel/install-qt-action": ("qt6", ""), "lukka/get-cmake": ("cmake", ""),
         "seanmiddleditch/gha-setup-ninja": ("ninja", ""), "ilammy/msvc-dev-cmd": ("msvc2022", ""),
         "microsoft/setup-msbuild": ("msvc2022", ""), "msys2/setup-msys2": ("msys2", ""),
         "pnpm/action-setup": ("node", ""), "mlugg/setup-zig": ("", ""), "subosito/flutter-action": ("", "")}
# What's left out, and why.
SKIP = {"actions/checkout": "", "actions/cache": "caches: wjtest's layers and caches do this",
        "actions/upload-artifact": "uploads: the recipe's artifacts are kept",
        "actions/download-artifact": "a stage's artifacts: [stages] passes them on",
        "softprops/action-gh-release": "releases", "codecov/codecov-action": "coverage uploads",
        "Swatinem/rust-cache": "caches: wjtest's caches do this"}


# What a line can't mean the same in sh and PowerShell.
SHELLISH = re.compile(r"&&|\|\||\$[A-Za-z_{(]|\bexport\b|\\$|\[\s|;\s*then\b|\n\S|`|\$env:", re.M)


def _version(v) -> str:
    s = str(v or "").strip()
    if not s or "${{" in s:
        return ""
    return s.removeprefix("v").rstrip(".x").rstrip(".*")


def _cond_oses(cond: str, oses: list[str]) -> list[str] | None:
    """The systems an `if:` keeps, when it's about the runner's system; None: not about that."""
    c = str(cond or "")
    m = re.findall(r"(?:runner\.os|matrix\.os)\s*(==|!=)\s*'([^']+)'", c)
    if not m and "startsWith(matrix.os" not in c and "contains(matrix.os" not in c:
        return None
    keep = set(oses)
    for op, val in m:
        o = os_of(val) or os_of(val.replace("Linux", "ubuntu"))
        keep = keep & {o} if op == "==" else keep - {o}
    for _fn, val in re.findall(r"(startsWith|contains)\(matrix\.os,\s*'([^']+)'\)", c):
        keep &= {os_of(val)}
    return sorted(keep)


def _job_oses(job: dict) -> list[str]:
    ro = job.get("runs-on")
    vals: list = []
    if isinstance(ro, list):
        vals = ro
    elif isinstance(ro, str) and "${{" not in ro:
        vals = [ro]
    else:
        matrix = (job.get("strategy") or {}).get("matrix") or {}
        if isinstance(matrix, dict):
            key = re.search(r"matrix\.([A-Za-z0-9_-]+)", str(ro or ""))
            k = key.group(1) if key else "os"
            vals = list(matrix.get(k) or []) + [i.get(k) for i in matrix.get("include") or [] if isinstance(i, dict)]
            vals = [v.get("runner") or v.get("os") if isinstance(v, dict) else v for v in vals]
    return sorted({os_of(v) for v in vals if v and os_of(v)})


def _score(jid: str, job: dict) -> tuple:
    steps = job.get("steps") or []
    runs = sum(1 for s in steps if isinstance(s, dict) and s.get("run"))
    named = bool(re.search(r"build|test|ci|check", f"{jid} {job.get('name', '')}", re.I))
    release = bool(re.search(r"release|deploy|publish|docs|lint|pages", f"{jid} {job.get('name', '')}", re.I))
    return (not release, named, len(_job_oses(job)), runs)


def ranked_jobs(doc) -> list[tuple[str, dict, tuple]]:
    """The workflow's jobs that run something, best first: (id, job, score). Build and test jobs
    before release, deploy, docs and lint ones (_score)."""
    jobs = (doc or {}).get("jobs") if isinstance(doc, dict) else None
    if not isinstance(jobs, dict):
        return []
    out = [(k, v, _score(k, v)) for k, v in jobs.items() if isinstance(v, dict)]
    return sorted([x for x in out if x[2][3]], key=lambda x: x[2], reverse=True)


def to_recipe(doc, name: str = "", job_id: str | None = None) -> dict:
    """A workflow's job (job_id, else its best build job) as a recipe proposal: its systems as
    on_os toolsets, its run steps as [[steps]] (with their shells, systems and folders), its
    checkout's submodules; "_skipped": what's left out and why."""
    jobs = (doc or {}).get("jobs") if isinstance(doc, dict) else None
    if not isinstance(jobs, dict) or not jobs:
        return {}
    if job_id is not None:
        jid, job = job_id, jobs.get(job_id)
    else:
        jid, job = max(((k, v) for k, v in jobs.items() if isinstance(v, dict)), key=lambda kv: _score(*kv), default=(None, None))
    if not isinstance(job, dict):
        return {}
    oses = _job_oses(job) or ["linux"]
    out: dict = {"description": f"from {name or 'the workflow'}, job {jid}"}
    skipped: list[str] = []
    tools: dict[str, list[str]] = {o: [] for o in oses}
    msys2: list[str] = []
    steps: list[dict] = []
    defaults_shell = (((job.get("defaults") or {}).get("run") or {}).get("shell") or "")
    for i, s in enumerate(job.get("steps") or []):
        if not isinstance(s, dict):
            continue
        keep = _cond_oses(s.get("if"), oses) if s.get("if") else None
        here = keep if keep is not None else oses
        if not here:
            continue
        label = str(s.get("name") or s.get("uses") or f"step {i + 1}")
        if s.get("uses"):
            action = str(s["uses"]).split("@")[0]
            w = s.get("with") or {}
            if action == "actions/checkout":
                if w.get("submodules"):
                    out["submodules"] = True
                if w.get("lfs"):
                    out["lfs"] = True
                continue
            if action in SETUP:
                ts, vkey = SETUP[action]
                if not ts:
                    skipped.append(f"{label}: no toolset for {action} yet")
                    continue
                v = _version(w.get(vkey)) if vkey else ""
                for o in here:
                    if (ts.startswith("msvc") or ts == "msys2") and o != "windows":
                        continue
                    tools.setdefault(o, []).append(f"{ts}={v}.*" if v else ts)
                if action == "msys2/setup-msys2":
                    msys2 += str(w.get("install") or "").split() + str(w.get("pacboy") or "").split()
                continue
            skipped.append(f"{label}: {SKIP.get(action) or action + ' (a JavaScript action: nothing to run here)'}")
            continue
        run = s.get("run")
        if not run:
            continue
        run = str(run)
        if "${{" in run:
            skipped.append(f"{label}: uses ${{{{ }}}} expressions (check the step)")
        st: dict = {"name": re.sub(r"\s+", " ", label)[:40], "run": run.rstrip("\n") + "\n" if "\n" in run else run}
        shell = str(s.get("shell") or defaults_shell or "")
        if shell.startswith("msys2"):
            st["shell"] = "msys2"
            here = [o for o in here if o == "windows"]
        elif shell in ("pwsh", "powershell"):
            st["shell"] = "pwsh"
        elif shell == "cmd":
            st["shell"] = "cmd"
            here = [o for o in here if o == "windows"]
        elif shell == "bash":
            if "windows" in here and len(here) == 1:
                st["shell"] = "msys2"            # bash on a Windows runner is Git's: MSYS2's here
            else:
                st["shell"] = "bash"
        if not here:
            continue
        if "shell" not in st and "windows" in here and len(here) > 1 and SHELLISH.search(run.strip()):
            # No shell, on several systems: Actions runs it in bash on Linux and macOS and in
            # PowerShell on Windows, as a recipe does (sh, pwsh); said, as a line may differ.
            skipped.append(f"{label}: one line for every system (sh, and PowerShell on Windows): check it there")
        if set(here) != set(oses):
            st["os"] = here[0] if len(here) == 1 else here
        if s.get("working-directory"):
            st["dir"] = str(s["working-directory"])
        if s.get("continue-on-error") is True:
            st["continue"] = True
        if s.get("env") and isinstance(s["env"], dict):
            st["env"] = {k: str(v) for k, v in s["env"].items() if "${{" not in str(v)}
        steps.append(st)
    if steps:
        out["steps"] = steps
    all_ts = [list(dict.fromkeys(tools[o])) for o in oses]
    if all_ts and all(t == all_ts[0] for t in all_ts):
        if all_ts[0]:
            out["toolsets"] = all_ts[0]
    else:
        out["on_os"] = {o: {"toolsets": list(dict.fromkeys(tools[o]))} for o in oses if tools[o]}
    if msys2:
        out["packages"] = {"msys2": msys2}
    if job.get("env") and isinstance(job["env"], dict):
        out["env"] = {k: str(v) for k, v in job["env"].items() if "${{" not in str(v)}
    out["_oses"] = oses
    if skipped:
        out["_skipped"] = skipped
    return out


# ---- build files: the toolsets they need ----------------------------------------------------------

FILES_TO_TOOLSETS = [("go.mod", ["go"]), ("Cargo.toml", ["rust", "c"]), ("pnpm-lock.yaml", ["node"]),
                     ("yarn.lock", ["node"]), ("package.json", ["node"]), ("meson.build", ["meson", "ninja", "c"]),
                     ("CMakeLists.txt", ["cmake", "ninja", "c"]), ("pyproject.toml", ["python"]),
                     ("setup.py", ["python"]), ("build.gradle", ["java"]), ("build.gradle.kts", ["java"]),
                     ("settings.gradle", ["java"]), ("settings.gradle.kts", ["java"]), ("pom.xml", ["java"])]


def toolsets_for(names: set[str], android: bool = False) -> list[str]:
    """The toolsets a project's top-level files ask for; android: an Android Gradle project's
    (recipes.gradle_kind), the SDK with its JDK."""
    out: list[str] = []
    for f, ts in FILES_TO_TOOLSETS:
        if f in names:
            out += ts
    if android:
        out = [t for t in out if t != "java"] + ["android-sdk"]       # the SDK's toolset brings its JDK
    return list(dict.fromkeys([*out, "git"])) if out else []
