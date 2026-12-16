# ruff: noqa
"""Keep line links in devdocs/ in step after source files change.

Rewrites `path#Lx-Ly` links under devdocs/ and the `from:`/`to:` citations of the tiers matrix
for every file changed since a base revision. Run it before committing:

    python3 scripts/shift_doc_line_links.py HEAD
"""

import re, subprocess, sys, pathlib

base = sys.argv[1]


def sh(*a):
    return subprocess.run(a, capture_output=True, text=True).stdout


linked = {}
for line in sh(
    "git",
    "grep",
    "-noE",
    r"[A-Za-z0-9_./-]+\.(py|ts|tsx|kt|swift|yml|toml|mjs)#L[0-9]+(-L[0-9]+)?",
    "--",
    "devdocs/docs",
    "devdocs/src",
).splitlines():
    f, _, m = line.split(":", 2)
    linked.setdefault(m.split("#")[0].removeprefix("gh:"), set()).add(f)
changed = set(sh("git", "diff", "--name-only", base).split())
for path in sorted(set(linked) & changed):
    hunks = []
    for h in re.finditer(
        r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@",
        sh("git", "diff", "-U0", base, "--", path),
        re.M,
    ):
        o, ol, n, nl = int(h[1]), int(h[2] or 1), int(h[3]), int(h[4] or 1)
        hunks.append((o, ol, n, nl))

    def m(x):
        d = 0
        for o, ol, n, nl in hunks:
            if ol == 0:
                if x > o:
                    d += nl
            elif x >= o + ol:
                d += nl - ol
            elif x >= o:
                return n if nl else max(n, 1)
        return x + d

    for f in linked[path]:
        p = pathlib.Path(f)
        s = p.read_text()

        def rep(g):
            a = m(int(g[1]))
            out = f"{path}#L{a}"
            if g[2]:
                out += f"-L{max(m(int(g[2])), a)}"
            return out

        t = re.sub(re.escape(path) + r"#L(\d+)(?:-L(\d+))?", rep, s)
        if t != s:
            p.write_text(t)
            print("shifted", f, "for", path)

# The tiers matrix cites lines as { path: "...", from: N, to: M, ... }.
mx = pathlib.Path("devdocs/src/components/playground/tiers/matrix.ts")
s = mx.read_text()


def hunks_for(path):
    out = []
    for h in re.finditer(
        r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@",
        sh("git", "diff", "-U0", base, "--", path),
        re.M,
    ):
        out.append((int(h[1]), int(h[2] or 1), int(h[3]), int(h[4] or 1)))
    return out


def mapper(hunks):
    def m(x):
        d = 0
        for o, ol, n, nl in hunks:
            if ol == 0:
                if x > o:
                    d += nl
            elif x >= o + ol:
                d += nl - ol
            elif x >= o:
                return max(n, 1)
        return x + d

    return m


def rep2(g):
    path = g[1]
    if path not in changed:
        return g[0]
    m = mapper(hunks_for(path))
    out = f'{{ path: "{path}", from: {m(int(g[2]))}'
    if g[3]:
        out += f", to: {m(int(g[3]))}"
    return out


t = re.sub(r'\{ path: "([^"]+)", from: (\d+)(?:, to: (\d+))?', rep2, s)
if t != s:
    mx.write_text(t)
    print("shifted matrix.ts")
