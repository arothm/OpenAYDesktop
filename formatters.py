"""Format a file after the model writes or edits it, with the formatter its project already uses.

Only formatters a project has set up run (nothing is installed or configured here):
  Biome     biome.json(c) in the file's folder or above, and node_modules/@biomejs/biome in that project
  Prettier  a Prettier config (.prettierrc*, prettier.config.*, or "prettier" in package.json) and node_modules/prettier
  Ruff      ruff.toml / .ruff.toml, or [tool.ruff] in pyproject.toml, with ruff on PATH (Python files)
  Black     [tool.black] in pyproject.toml, with black on PATH (Python files)
  gofmt     on PATH (Go files)
  rustfmt   on PATH, with a Cargo.toml above the file (Rust files; the edition comes from it)
Node formatters run through node with their JavaScript entry point (no .cmd files, no shell). A formatter that fails
or takes too long leaves the file as written; the result says so.
"""

import json
import os
import re
import shutil
import subprocess

TIMEOUT = 20
MAX_BYTES = 2_000_000
PRETTIER_EXT = {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts", ".json", ".jsonc", ".css", ".scss", ".less",
                ".html", ".vue", ".svelte", ".md", ".mdx", ".yaml", ".yml", ".graphql", ".gql", ".astro"}
BIOME_EXT = {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts", ".json", ".jsonc", ".css", ".graphql", ".gql"}
PRETTIER_CONFIGS = (".prettierrc", ".prettierrc.json", ".prettierrc.json5", ".prettierrc.yaml", ".prettierrc.yml", ".prettierrc.toml",
                    ".prettierrc.js", ".prettierrc.cjs", ".prettierrc.mjs", ".prettierrc.ts", "prettier.config.js",
                    "prettier.config.cjs", "prettier.config.mjs", "prettier.config.ts")
PRETTIER_ENTRIES = (("prettier", "bin", "prettier.cjs"), ("prettier", "bin-prettier.js"))
BIOME_ENTRIES = (("@biomejs", "biome", "bin", "biome"),)
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _parents(path, stop):
    """Folders from the file's own up to stop (a shared folder), inclusive."""
    d, stop = os.path.dirname(os.path.abspath(path)), os.path.normcase(os.path.abspath(stop))
    while True:
        yield d
        if os.path.normcase(d) == stop:
            return
        up = os.path.dirname(d)
        if up == d:
            return
        d = up


def _read(path, limit=200_000):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read(limit)
    except OSError:
        return ""


def _node_entry(project, entries):
    for parts in entries:
        p = os.path.join(project, "node_modules", *parts)
        if os.path.isfile(p):
            return p
    return None


def _pyproject_has(folder, section):
    return ("[tool.%s" % section) in _read(os.path.join(folder, "pyproject.toml"))


def find(path, root):
    """(name, command, cwd) for the formatter this file's project uses, or None."""
    ext = os.path.splitext(path)[1].lower()
    folders = list(_parents(path, root))
    if ext in PRETTIER_EXT or ext in BIOME_EXT:
        node = shutil.which("node")
        if not node:
            return None
        for d in folders:
            if ext in BIOME_EXT and any(os.path.isfile(os.path.join(d, n)) for n in ("biome.json", "biome.jsonc")):
                entry = _node_entry(d, BIOME_ENTRIES)
                if entry:
                    return "Biome", [node, entry, "format", "--write", path], d
            has_prettier = any(os.path.isfile(os.path.join(d, n)) for n in PRETTIER_CONFIGS)
            if not has_prettier and os.path.isfile(os.path.join(d, "package.json")):
                try:
                    has_prettier = "prettier" in json.loads(_read(os.path.join(d, "package.json")) or "{}")
                except ValueError:
                    has_prettier = False
            if has_prettier and ext in PRETTIER_EXT:
                for p in folders[folders.index(d):]:  # node_modules may sit higher up (a monorepo)
                    entry = _node_entry(p, PRETTIER_ENTRIES)
                    if entry:
                        return "Prettier", [node, entry, "--write", "--log-level", "warn", path], d
                return None
        return None
    if ext in (".py", ".pyi"):
        for d in folders:
            ruff = shutil.which("ruff")
            if ruff and (os.path.isfile(os.path.join(d, "ruff.toml")) or os.path.isfile(os.path.join(d, ".ruff.toml")) or _pyproject_has(d, "ruff")):
                return "Ruff", [ruff, "format", path], d
            black = shutil.which("black")
            if black and _pyproject_has(d, "black"):
                return "Black", [black, "-q", path], d
        return None
    if ext == ".go":
        gofmt = shutil.which("gofmt")
        return ("gofmt", [gofmt, "-w", path], os.path.dirname(path)) if gofmt else None
    if ext == ".rs":
        rustfmt = shutil.which("rustfmt")
        if not rustfmt:
            return None
        for d in folders:
            cargo = os.path.join(d, "Cargo.toml")
            if os.path.isfile(cargo):
                m = re.search(r'^\s*edition\s*=\s*"(\d{4})"', _read(cargo), re.M)
                return "rustfmt", [rustfmt, "--edition", m.group(1) if m else "2021", path], d
        return None
    return None


def run(path, root):
    """Format path in place. Returns a sentence for the tool result ("" when no formatter applies)."""
    try:
        if os.path.getsize(path) > MAX_BYTES:
            return ""
        found = find(path, root)
    except OSError:
        return ""
    if not found:
        return ""
    name, cmd, cwd = found
    try:
        with open(path, "rb") as f:
            before = f.read()
        r = subprocess.run(cmd, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, timeout=TIMEOUT, creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        return " %s took longer than %d s, so the file was left as written." % (name, TIMEOUT)
    except OSError as e:
        return " %s couldn't run (%s), so the file was left as written." % (name, e)
    if r.returncode != 0:
        err = " ".join((r.stderr or r.stdout or b"").decode("utf-8", "replace").split())[:300]
        return " %s couldn't format it, so it was left as written: %s" % (name, err or "exit code %d" % r.returncode)
    try:
        with open(path, "rb") as f:
            changed = f.read() != before
    except OSError:
        changed = False
    return (" Formatted with %s; read the file again before editing it." % name) if changed else (" Already formatted (%s)." % name)
