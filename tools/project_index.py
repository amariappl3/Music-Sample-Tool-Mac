#!/usr/bin/env python3
"""Search the project by meaning-ish keywords and find code without reading it line by line (the project index).

The package is large (about 75,000 lines in 170 files). This tool cuts every
file into small pieces that each answer one question, and ranks those pieces
against a few words you type, the way a search engine does (BM25 ranking):

  - Python files: one piece per function, method and class, plus the module's
    opening description. Each piece knows its name, its lines, its first
    description line and every name it uses (so "who calls this?" is exact).
  - Markdown files: one piece per heading.
  - The Word guide (docs/*.docx): one piece per heading, numbered by paragraph.
  - Anything else (the launcher, TOML, YAML, lock files): pieces of 60 lines.

Nothing is stored: the index is built each time from the files as they are
now (well under two seconds), so it can never be out of date. Standard
library only, so it runs before any dependency is installed, and the same
file in the Linux and Mac copies.

Commands (run from the package folder, or pass --root FOLDER):

    python3 tools/project_index.py search "mpv start timeout"   rank pieces by these words
    python3 tools/project_index.py search cookies --in 'ytmusic_gui/*'   only in matching paths
    python3 tools/project_index.py def apply_update             where a function or class is defined
    python3 tools/project_index.py refs apply_update            every function that uses that name
    python3 tools/project_index.py show ytmusic_cli/updates.py:apply_update   print one piece
    python3 tools/project_index.py show ytmusic_cli/updates.py:120            the piece holding line 120
    python3 tools/project_index.py outline ytmusic_cli/updates.py             a file's functions and lines
    python3 tools/project_index.py map                          rewrite docs/CODEMAP.md
    python3 tools/project_index.py map --check                  exit 1 when docs/CODEMAP.md is out of date
    python3 tools/project_index.py callers                      'Called by' lines that miss a caller or name a non-caller
    python3 tools/project_index.py callers --fix                rewrite those lines (plain lists only)

Add --json to search, def, refs or callers for output a program can read.

Exit codes: 0 done (for map --check and callers: nothing to report),
1 something to report, 2 bad arguments.
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import json
import math
import os
import re
import subprocess
import sys
import textwrap
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple
from xml.etree import ElementTree

# Files never indexed: recordings and history that would drown every search in old text.
# They can still be searched with --all.
NOISY: Tuple[str, ...] = ("tests/fixtures/*", "*.lock", "CHANGELOG.md", "updates/*", "tests/legacy/*")
# Suffixes that are never text.
BINARY_SUFFIXES: Set[str] = {".png", ".jpg", ".jpeg", ".gif", ".icns", ".ico", ".wav", ".mp3", ".m4a", ".flac",
                             ".opus", ".zip", ".gz", ".pdf", ".pyc"}
# Pieces of plain text files: this many lines, overlapping by OVERLAP so a match on a boundary is kept whole.
WINDOW = 60
OVERLAP = 10
# Where the generated map goes (relative to the package folder).
CODEMAP = "docs/CODEMAP.md"
# The folders whose Python files the map and the caller audit cover, in this order.
CODE_FOLDERS: Tuple[str, ...] = ("ytmusic_cli", "ytmusic_gui", "Subprocesses", "tools")
# A launcher is named after its version and platform (15.5.0_Linux.py); its name is never written here
# literally, because tools/bump_version.py rewrites that pattern.
LAUNCHER_RE = re.compile(r"^\d+\.\d+\.\d+_(Linux|Mac)\.py$")
# BM25's two settings (the usual values).
BM25_K1 = 1.4
BM25_B = 0.75
# How much more a word counts when it is in the piece's name, its path or its description.
NAME_WEIGHT = 4
PATH_WEIGHT = 2
DOC_WEIGHT = 2
# Words too common to help a search.
STOPWORDS: Set[str] = set("""
a an and are as at be by for from has have in is it its of on or that the this to was were will with not no
self cls none true false return def if else elif import from try except raise pass
""".split())
CALLED_BY_RE = re.compile(r"Called by:(.*?)(?:\n\s*\n|\Z)", re.S)
# A 'Called by' line that describes a group of callers instead of listing them all.
GROUP_RE = re.compile(r"\b(e\.g\.|every|many|most|almost|all the|any|others?|functions|commands|modules|methods)\b", re.I)
CALLER_NAME_RE = re.compile(r"([A-Za-z_][\w\.]*)\(\)")


@dataclass
class Piece:
    """One searchable piece of a file: a function, a heading's section, or a window of lines.

    Called by: the chunkers (python_pieces(), markdown_pieces(), docx_pieces(), text_pieces()).
    """

    path: str
    start: int                    # first line (for .docx: first paragraph), counted from 1
    end: int                      # last line, included
    kind: str                     # module, class, function, method, section, text
    name: str = ""                # the qualified name (Class.method) or the heading
    signature: str = ""           # def name(args) for code
    doc: str = ""                 # the first line of its description
    text: str = ""                # the piece's own text, for ranking and for show
    uses: Set[str] = field(default_factory=set)   # names this code uses (calls, attributes, variables)
    called_by: str = ""           # the text of its 'Called by' line, when it has one
    bare: Set[str] = field(default_factory=set)   # of uses: the bare names (f(), x)
    attrs: Set[str] = field(default_factory=set)  # of uses: the attribute names (obj.f)
    imports: Set[str] = field(default_factory=set)   # module pieces only: every name and module the file imports

    @property
    def where(self) -> str:
        """path:start-end, the form an editor or a reader can jump to.

        Called by: print_hits(), cmd_def(), cmd_refs(), cmd_callers(), audit_called_by(), cmd_show(),
        fix_called_by().
        """
        return f"{self.path}:{self.start}" if self.start == self.end else f"{self.path}:{self.start}-{self.end}"


# ---------------------------------------------------------------------------- which files


def list_files(root: Path, include_noisy: bool) -> List[str]:
    """The text files of the package, as posix paths relative to root, sorted.

    git's list is used when root is a checkout (tracked files plus new, not-ignored ones),
    so .venv and every ignored file is skipped without a list kept here. git runs with every
    GIT_* variable removed and fsmonitor off (the same rule as tools/check_copies.py).
    Called by: build_index().
    """
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    names: Optional[List[str]] = None
    try:
        done = subprocess.run(["git", "-c", "core.fsmonitor=false", "-C", str(root), "ls-files", "-z",
                               "--cached", "--others", "--exclude-standard"],
                              capture_output=True, env=env, timeout=60, check=False)
        if done.returncode == 0:
            names = [n for n in done.stdout.decode("utf-8", "surrogateescape").split("\0") if n]
    except (OSError, subprocess.SubprocessError):
        names = None
    if names is None:
        skip = {".git", ".venv", "__pycache__", ".ruff_cache", ".mypy_cache", ".pytest_cache"}
        names = [p.relative_to(root).as_posix() for p in root.rglob("*")
                 if p.is_file() and not skip.intersection(p.relative_to(root).parts)]
    kept = []
    for name in names:
        path = root / name
        if not path.is_file() or path.is_symlink() or path.suffix.lower() in BINARY_SUFFIXES:
            continue
        if not include_noisy and any(fnmatch.fnmatch(name, pattern) for pattern in NOISY):
            continue
        kept.append(name)
    return sorted(kept)


# ---------------------------------------------------------------------------- cutting files into pieces


def _first_line(doc: Optional[str]) -> str:
    """The first non-empty line of a description, or "".

    Called by: python_pieces().
    """
    for line in (doc or "").splitlines():
        if line.strip():
            return line.strip()
    return ""


def _names_used(node: ast.AST) -> Set[str]:
    """Every bare name and attribute name that appears in node (calls included).

    Called by: python_pieces().
    """
    found: Set[str] = set()
    for inner in ast.walk(node):
        if isinstance(inner, ast.Name):
            found.add(inner.id)
        elif isinstance(inner, ast.Attribute):
            found.add(inner.attr)
        elif isinstance(inner, ast.Constant) and isinstance(inner.value, str) and inner.value.isidentifier():
            found.add(inner.value)    # getattr(module, "name"), callbacks named in strings
    return found


def _bare_names(node: ast.AST) -> Set[str]:
    """The bare names in node (f(x) gives f and x; obj.f() gives obj only).

    Called by: python_pieces().
    """
    return {inner.id for inner in ast.walk(node) if isinstance(inner, ast.Name)}


def _attribute_names(node: ast.AST) -> Set[str]:
    """The attribute names in node (obj.f() gives f).

    Called by: python_pieces().
    """
    return {inner.attr for inner in ast.walk(node) if isinstance(inner, ast.Attribute)}


def _imported_names(tree: ast.AST) -> Set[str]:
    """Every name a file imports, anywhere in it (imports inside functions included).

    `from .playback import MpvSession` gives MpvSession and playback; `import json` gives json;
    `from . import storage` gives storage.
    Called by: python_pieces().
    """
    found: Set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.asname or alias.name.split(".")[-1])
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                found.add(node.module.split(".")[-1])
            for alias in node.names:
                found.add(alias.name)
                if alias.asname:
                    found.add(alias.asname)
    return found


def _signature(node: ast.AST) -> str:
    """def name(args) or class Name(bases), on one line, without the body.

    Called by: python_pieces().
    """
    if isinstance(node, ast.ClassDef):
        bases = ", ".join(ast.unparse(base) for base in node.bases)
        return f"class {node.name}({bases})" if bases else f"class {node.name}"
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
        returns = f" -> {ast.unparse(node.returns)}" if node.returns else ""
        return f"{prefix} {node.name}({ast.unparse(node.args)}){returns}"
    return ""


def python_pieces(path: str, text: str) -> List[Piece]:
    """One piece for the module's opening, and one for each class, function and method.

    A function defined inside another function stays in its parent's piece. A class's
    own piece covers its lines up to its first method, so a method's text is not counted twice.
    A file that is not valid Python (or a shell script) falls back to text_pieces().
    Called by: pieces_for().
    """
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return text_pieces(path, text)
    lines = text.splitlines()
    pieces: List[Piece] = []
    body_start = next((getattr(n, "lineno", 1) for n in tree.body
                       if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))), len(lines) + 1)
    module_end = max(1, body_start - 1)
    module_doc = ast.get_docstring(tree) or ""
    top_level_uses = set()
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            top_level_uses |= _names_used(node)
    pieces.append(Piece(path, 1, module_end, "module", Path(path).name, "", _first_line(module_doc),
                        "\n".join(lines[:module_end]), top_level_uses, imports=_imported_names(tree)))

    def visit(node: ast.AST, prefix: str, in_class: bool) -> None:
        """Add pieces for node's functions and classes (methods get Class.method names).

        Called by: python_pieces() (and itself, for classes).
        """
        for child in ast.iter_child_nodes(node):
            if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            start = min([child.lineno] + [d.lineno for d in child.decorator_list])
            end = child.end_lineno or child.lineno
            doc = ast.get_docstring(child) or ""
            called = CALLED_BY_RE.search(doc)
            qual = f"{prefix}{child.name}"
            if isinstance(child, ast.ClassDef):
                first_method = next((c.lineno for c in child.body
                                     if isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))), None)
                own_end = (first_method - 1) if first_method else end
                pieces.append(Piece(path, start, own_end, "class", qual, _signature(child), _first_line(doc),
                                    "\n".join(lines[start - 1:own_end]), _names_used(child),
                                    called.group(1).strip() if called else "", _bare_names(child),
                                    _attribute_names(child)))
                visit(child, qual + ".", True)
            else:
                pieces.append(Piece(path, start, end, "method" if in_class else "function", qual,
                                    _signature(child), _first_line(doc), "\n".join(lines[start - 1:end]),
                                    _names_used(child), called.group(1).strip() if called else "",
                                    _bare_names(child), _attribute_names(child)))

    visit(tree, "", False)
    return pieces


def markdown_pieces(path: str, text: str) -> List[Piece]:
    """One piece per heading (the text before the first heading is its own piece).

    Called by: pieces_for().
    """
    lines = text.splitlines()
    starts = [i for i, line in enumerate(lines) if re.match(r"#{1,6} ", line)]
    if not starts or starts[0] != 0:
        starts = [0] + starts
    pieces = []
    for n, begin in enumerate(starts):
        finish = (starts[n + 1] if n + 1 < len(starts) else len(lines))
        if finish <= begin:
            continue
        heading = lines[begin].lstrip("#").strip() if lines[begin].startswith("#") else Path(path).name
        body = "\n".join(lines[begin:finish])
        first = next((line.strip() for line in lines[begin + 1:finish] if line.strip()), "")
        pieces.append(Piece(path, begin + 1, finish, "section", heading, "", first[:160], body))
    return pieces


def docx_paragraphs(file: Path) -> List[Tuple[str, str]]:
    """The paragraphs of a Word file as (style, text), in order. Read with zipfile and ElementTree only.

    The file is read as untrusted: only word/document.xml is opened, and a file that is not a
    valid Word file gives an empty list.
    Called by: docx_pieces().
    """
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    try:
        with zipfile.ZipFile(file) as archive:
            info = archive.getinfo("word/document.xml")
            if info.file_size > 50_000_000:
                return []
            root = ElementTree.fromstring(archive.read(info))
    except (OSError, KeyError, zipfile.BadZipFile, ElementTree.ParseError):
        return []
    found = []
    for para in root.iter(f"{ns}p"):
        style_el = para.find(f"{ns}pPr/{ns}pStyle")
        style = style_el.get(f"{ns}val", "") if style_el is not None else ""
        words = "".join(t.text or "" for t in para.iter(f"{ns}t"))
        found.append((style, words))
    return found


def docx_pieces(path: str, file: Path) -> List[Piece]:
    """One piece per heading of a Word file; "lines" are paragraph numbers.

    Called by: pieces_for().
    """
    paras = docx_paragraphs(file)
    pieces: List[Piece] = []
    begin, heading = 0, Path(path).name
    for n, (style, words) in enumerate(paras + [("Heading1", "")]):
        if style.lower().startswith(("heading", "title")) or n == len(paras):
            if n > begin:
                chunk = [w for _, w in paras[begin:n]]
                first = next((w for w in chunk[1:] if w.strip()), "")
                pieces.append(Piece(path, begin + 1, n, "section", heading, "", first[:160], "\n".join(chunk)))
            begin, heading = n, words.strip() or heading
    return pieces


def text_pieces(path: str, text: str) -> List[Piece]:
    """Windows of WINDOW lines that overlap by OVERLAP lines.

    Called by: pieces_for(), python_pieces() (for a file that is not valid Python).
    """
    lines = text.splitlines()
    pieces = []
    step = WINDOW - OVERLAP
    for begin in range(0, max(1, len(lines)), step):
        finish = min(len(lines), begin + WINDOW)
        pieces.append(Piece(path, begin + 1, max(begin + 1, finish), "text", Path(path).name, "", "",
                            "\n".join(lines[begin:finish])))
        if finish >= len(lines):
            break
    return pieces


def pieces_for(root: Path, path: str) -> List[Piece]:
    """Cut one file into pieces by its type.

    Called by: build_index().
    """
    file = root / path
    if path.endswith(".docx"):
        return docx_pieces(path, file)
    try:
        text = file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    if path.endswith(".py"):
        return python_pieces(path, text)
    if path.endswith(".md"):
        return markdown_pieces(path, text)
    return text_pieces(path, text)


# ---------------------------------------------------------------------------- ranking


def words(text: str) -> List[str]:
    """The search words in text: lower case, snake_case and camelCase split, plurals folded, stopwords dropped.

    "apply_update" gives apply, update and apply_update; "MainWindow" gives main, window and mainwindow.
    Called by: Index.__init__(), Index.search(), _best_lines(), docx_paragraphs(), docx_pieces().
    """
    found: List[str] = []
    for whole in re.findall(r"[A-Za-z_][A-Za-z0-9_]*|\d+", text):
        parts = [p for p in whole.split("_") if p]
        split_parts: List[str] = []
        for part in parts:
            split_parts.extend(re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", part) or [part])
        lowered = [p.lower() for p in split_parts]
        if len(lowered) > 1:
            found.append(whole.lower().strip("_"))
        found.extend(lowered)
    kept = []
    for word in found:
        if word in STOPWORDS or len(word) < 2:
            continue
        if len(word) > 4 and word.endswith("ies"):
            word = word[:-3] + "y"
        elif len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        kept.append(word)
    return kept


class Index:
    """Every piece of the package and the word counts BM25 needs.

    Called by: build_index().
    """

    def __init__(self, pieces: List[Piece]) -> None:
        """Count each piece's words once (the name, path and description count extra).

        Called by: build_index().
        """
        self.pieces = pieces
        self.counts: List[Counter[str]] = []
        self.lengths: List[int] = []
        self.doc_freq: Counter[str] = Counter()
        for piece in pieces:
            counts: Counter[str] = Counter(words(piece.text))
            for word in words(piece.name):
                counts[word] += NAME_WEIGHT
            for word in words(piece.path):
                counts[word] += PATH_WEIGHT
            for word in words(piece.doc + " " + piece.signature):
                counts[word] += DOC_WEIGHT
            self.counts.append(counts)
            self.lengths.append(sum(counts.values()))
            self.doc_freq.update(counts.keys())
        self.average = (sum(self.lengths) / len(self.lengths)) if self.lengths else 1.0

    def search(self, query: str, limit: int, path_glob: Optional[str] = None) -> List[Tuple[float, Piece]]:
        """The best pieces for query, best first, as (score, piece).

        Called by: cmd_search().
        """
        terms = list(dict.fromkeys(words(query)))
        total = len(self.pieces)
        scored = []
        for n, piece in enumerate(self.pieces):
            if path_glob and not fnmatch.fnmatch(piece.path, path_glob):
                continue
            counts = self.counts[n]
            score = 0.0
            for term in terms:
                freq = counts.get(term, 0)
                if not freq:
                    continue
                idf = math.log(1 + (total - self.doc_freq[term] + 0.5) / (self.doc_freq[term] + 0.5))
                norm = freq + BM25_K1 * (1 - BM25_B + BM25_B * self.lengths[n] / self.average)
                score += idf * freq * (BM25_K1 + 1) / norm
            if score > 0:
                scored.append((score, piece))
        scored.sort(key=lambda pair: (-pair[0], pair[1].path, pair[1].start))
        return scored[:limit]

    def by_name(self, name: str) -> List[Piece]:
        """Pieces of code whose name is name, or ends with .name (methods).

        Called by: cmd_def().
        """
        return [p for p in self.pieces if p.kind in ("class", "function", "method")
                and (p.name == name or p.name.endswith("." + name))]


def build_index(root: Path, include_noisy: bool = False) -> Index:
    """Read every text file under root and return the searchable index.

    Called by: main().
    """
    pieces: List[Piece] = []
    for path in list_files(root, include_noisy):
        pieces.extend(pieces_for(root, path))
    return Index(pieces)


# ---------------------------------------------------------------------------- commands


def _best_lines(piece: Piece, query: str, count: int = 2) -> List[Tuple[int, str]]:
    """The lines of a piece that hold the most query words, as (line number, text).

    Called by: print_hits().
    """
    terms = set(words(query))
    scored = []
    for offset, line in enumerate(piece.text.splitlines()):
        hits = len(terms.intersection(words(line)))
        if hits:
            scored.append((-hits, offset, line.strip()))
    scored.sort()
    return sorted((piece.start + offset, line[:150]) for _, offset, line in scored[:count])


def print_hits(hits: Sequence[Tuple[float, Piece]], query: str) -> None:
    """Print search results: where, what kind, the name, its description and the best matching lines.

    Called by: cmd_search().
    """
    for score, piece in hits:
        label = piece.signature or piece.name
        print(f"{score:6.2f}  {piece.where}  [{piece.kind}] {label}")
        if piece.doc:
            print(f"        {piece.doc[:150]}")
        for number, line in _best_lines(piece, query):
            print(f"        {number}: {line}")


def _piece_json(piece: Piece, score: Optional[float] = None) -> Dict[str, object]:
    """A piece as a dictionary for --json (its text left out).

    Called by: cmd_search(), cmd_def(), cmd_refs().
    """
    found: Dict[str, object] = {"path": piece.path, "start": piece.start, "end": piece.end, "kind": piece.kind,
                                "name": piece.name, "signature": piece.signature, "doc": piece.doc}
    if score is not None:
        found["score"] = round(score, 3)
    return found


def cmd_search(index: Index, args: argparse.Namespace) -> int:
    """search: the best pieces for the words given.

    Called by: main().
    """
    hits = index.search(args.query, args.limit, args.within)
    if args.json:
        print(json.dumps([_piece_json(piece, score) for score, piece in hits], indent=1))
    else:
        print_hits(hits, args.query)
    return 0 if hits else 1


def cmd_def(index: Index, args: argparse.Namespace) -> int:
    """def: where a function, method or class is defined.

    Called by: main().
    """
    found = index.by_name(args.name)
    if args.json:
        print(json.dumps([_piece_json(p) for p in found], indent=1))
    for piece in found if not args.json else []:
        print(f"{piece.where}  {piece.signature}")
        if piece.doc:
            print(f"    {piece.doc}")
    return 0 if found else 1


def find_users(index: Index, name: str) -> List[Piece]:
    """Every piece of Python code that uses name (a call, an attribute, or a name in a string), its own piece left out.

    Called by: cmd_refs().
    """
    return [p for p in index.pieces if name in p.uses and p.name.split(".")[-1] != name]


def cmd_refs(index: Index, args: argparse.Namespace) -> int:
    """refs: every function, method or module that uses a name.

    Called by: main().
    """
    found = find_users(index, args.name)
    if args.json:
        print(json.dumps([_piece_json(p) for p in found], indent=1))
    for piece in found if not args.json else []:
        print(f"{piece.where}  {piece.name}")
    return 0 if found else 1


def cmd_show(index: Index, args: argparse.Namespace) -> int:
    """show: print one piece with line numbers, chosen by path:name or path:line.

    Called by: main().
    """
    path, _, what = args.target.rpartition(":")
    if not path:
        path, what = what, ""
    candidates = [p for p in index.pieces if p.path == path]
    if what.isdigit():
        number = int(what)
        holding = [p for p in candidates if p.start <= number <= p.end]
        chosen = min(holding, key=lambda p: p.end - p.start) if holding else None
    elif what:
        chosen = next((p for p in candidates if p.name == what or p.name.endswith("." + what)), None)
    else:
        chosen = candidates[0] if candidates else None
    if chosen is None:
        print(f"nothing found for {args.target}", file=sys.stderr)
        return 1
    print(f"# {chosen.where}  [{chosen.kind}] {chosen.name}")
    for offset, line in enumerate(chosen.text.splitlines()):
        print(f"{chosen.start + offset:5d}  {line}")
    return 0


def cmd_outline(index: Index, args: argparse.Namespace) -> int:
    """outline: one line per piece of a file (its kind, lines, name and description).

    Called by: main().
    """
    found = [p for p in index.pieces if p.path == args.path]
    for piece in found:
        indent = "    " if piece.kind == "method" else ""
        print(f"{piece.start:5d}-{piece.end:<5d} {indent}{piece.signature or piece.name}")
        if piece.doc and piece.kind != "text":
            print(f"{'':12}{indent}{piece.doc[:140]}")
    return 0 if found else 1


def _code_files(index: Index) -> List[str]:
    """The Python files of the map, in CODE_FOLDERS order, then the top-level .py files (the launcher first).

    Called by: render_codemap().
    """
    paths = sorted({p.path for p in index.pieces if p.path.endswith(".py")})
    ordered = [p for p in paths if "/" not in p and LAUNCHER_RE.match(p)]
    ordered += [p for p in paths if "/" not in p and not LAUNCHER_RE.match(p)]
    for folder in CODE_FOLDERS:
        ordered += [p for p in paths if p.startswith(folder + "/")]
    return ordered


def render_codemap(index: Index) -> str:
    """docs/CODEMAP.md's text: every code file, what it holds, and its classes and functions with their lines.

    Line numbers are left out on purpose, so an edit inside a function does not make the map
    stale; `def NAME` gives the line. The test files and documents are listed by name with
    their first description line.
    Called by: cmd_map().
    """
    out = ["# Code map", "",
           "Generated by `python3 tools/project_index.py map`; do not edit by hand. "
           "`python3 tools/project_index.py map --check` says when it is out of date.", "",
           "Find anything faster with the project index (standard library only, nothing to install):", "",
           "    python3 tools/project_index.py search \"words about what you need\"",
           "    python3 tools/project_index.py def NAME       where it is defined, with its line",
           "    python3 tools/project_index.py refs NAME      everything that uses it",
           "    python3 tools/project_index.py show FILE:NAME print just that function", "",
           "Each entry is the name and the first line of its description.", ""]
    by_path: Dict[str, List[Piece]] = defaultdict(list)
    for piece in index.pieces:
        by_path[piece.path].append(piece)
    current_folder = None
    for path in _code_files(index):
        folder = path.rsplit("/", 1)[0] if "/" in path else "(top level)"
        if folder == "tests" or folder.startswith("tests/"):
            continue
        if folder != current_folder:
            out += [f"## {folder}", ""]
            current_folder = folder
        pieces = by_path[path]
        module = pieces[0] if pieces and pieces[0].kind == "module" else None
        name = "the launcher (named after its version)" if LAUNCHER_RE.match(path) else f"`{path}`"
        out.append(f"### {name}")
        if module and module.doc:
            # A leading bare version ("15.4.6 — ...") is left out: tools/bump_version.py changes it in the
            # code, and the map would then be out of date after every release.
            out.append(re.sub(r"^\d+\.\d+\.\d+ — ", "", module.doc))
        out.append("")
        for piece in pieces:
            if piece.kind not in ("class", "function", "method"):
                continue
            indent = "  " if piece.kind == "method" else ""
            summary = f": {piece.doc}" if piece.doc else ""
            out.append(f"{indent}- `{piece.name}`{summary}")
        out.append("")
    tests = [p for p in _code_files(index) if p.startswith("tests/") and "/" not in p[len("tests/"):]]
    if tests:
        out += ["## tests", ""]
        for path in tests:
            module = by_path[path][0] if by_path[path] else None
            doc = module.doc if module and module.kind == "module" else ""
            doc = re.sub(r"^tests/\S+?:\s*", "", doc)
            out.append(f"- `{path}`" + (f": {doc}" if doc else ""))
        out.append("")
    documents = sorted({p.path for p in index.pieces if p.path.endswith((".md", ".docx"))} - {CODEMAP})
    if documents:
        out += ["## Documents", "", "Search their sections with `search WORDS --in 'PATTERN'`.", ""]
        for path in documents:
            headings = [p.name for p in by_path[path] if p.kind == "section"][:1]
            out.append(f"- `{path}`" + (f": {headings[0]}" if headings and headings[0] != Path(path).name else ""))
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def cmd_map(index: Index, args: argparse.Namespace, root: Path) -> int:
    """map: write docs/CODEMAP.md, or with --check say whether it is current.

    Called by: main().
    """
    target = root / CODEMAP
    text = render_codemap(index)
    if args.check:
        current = target.read_text(encoding="utf-8") if target.is_file() else ""
        if current == text:
            print(f"{CODEMAP} is up to date")
            return 0
        print(f"{CODEMAP} is out of date: run  python3 tools/project_index.py map")
        return 1
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    print(f"wrote {CODEMAP} ({text.count(chr(10))} lines)")
    return 0


def _really_uses(user: Piece, target: Piece, imports: Dict[str, Set[str]], strict: bool,
                 reexports: Optional[Dict[str, Set[str]]] = None) -> bool:
    """Whether user's code can mean target when it uses target's name.

    Same file: any use counts. Another file: a bare name counts only when that file imports
    the name; an attribute (module.name) only when that file imports target's module, or a
    module that imports the name itself (services.set_ui reaches ui.set_ui).
    A method is reached through objects whose type the index cannot see: with strict False
    any obj.method use counts (to clear a listed caller), with strict True only uses in a
    function that names the method's class itself (to claim a missing caller).
    Called by: audit_called_by().
    """
    short = target.name.split(".")[-1]
    if short not in user.bare and short not in user.attrs:
        return False    # a name only in a string (a trace label, getattr) is not a call
    if target.kind == "method":
        owner = target.name.split(".")[0]
        if user.name.startswith(owner + "."):
            return True     # self.method() inside its own class
        if strict:
            return short in user.attrs and owner in user.uses
    if user.path == target.path:
        return True
    names = imports.get(user.path, set())
    if short in user.bare and short in names:
        return True
    attribute = short in user.attrs
    if target.kind == "method":
        return attribute
    via = any(short in (reexports or {}).get(stem, set()) for stem in names)
    return attribute and (Path(target.path).stem in names or short in names or via)


def audit_called_by(index: Index) -> List[Dict[str, object]]:
    """Compare every 'Called by' line in the code folders with who really uses the function.

    Two kinds of finding:
      - "not a caller": a function named in the line exists but no longer uses this name;
      - "missing": a function in the package uses this name but the line does not mention it.
    Only functions whose name is defined once are judged (a common name such as run is
    ambiguous), and uses from tests (and, for the program's own functions, from tools/) are
    left out: 'Called by' lines name the program's callers.
    A use counts only when it can mean this function (see _really_uses()).
    Called by: cmd_callers().
    """
    in_scope = [p for p in index.pieces
                if p.path.endswith(".py") and (p.path.split("/")[0] in CODE_FOLDERS or "/" not in p.path)]
    imports = {p.path: p.imports for p in in_scope if p.kind == "module"}
    reexports = {Path(path).stem: names for path, names in imports.items()}
    code = [p for p in in_scope if p.kind in ("function", "method")]
    defined: Counter[str] = Counter(p.name.split(".")[-1] for p in code)
    by_short: Dict[str, List[Piece]] = defaultdict(list)
    for piece in code:
        by_short[piece.name.split(".")[-1]].append(piece)
    findings: List[Dict[str, object]] = []
    for piece in code:
        if not piece.called_by:
            continue
        short = piece.name.split(".")[-1]
        if short.startswith("__") or defined[short] != 1:
            continue
        listed = {token.split(".")[-1] for token in CALLER_NAME_RE.findall(piece.called_by)}
        loose = {u.name.split(".")[-1] for u in code if u is not piece and _really_uses(u, piece, imports, False, reexports)}
        shown = {u.name.split(".")[-1]: _caller_label(u, piece) for u in code
                 if u is not piece and _really_uses(u, piece, imports, True, reexports)
                 and (not u.path.startswith("tools/") or piece.path.startswith("tools/"))}
        users = set(shown)
        for name in sorted(listed):
            if name in by_short and name not in loose and name != short:
                findings.append({"where": piece.where, "function": piece.name, "kind": "not a caller",
                                 "caller": name})
        if not listed or GROUP_RE.search(piece.called_by):
            continue    # a group ("every command that ...", "3 functions, e.g. ..."): not a full list
        for name in sorted(users - listed):
            if name == short or re.search(rf"\b{re.escape(name)}\b", piece.called_by):
                continue    # written without (), or as Class.name
            findings.append({"where": piece.where, "function": piece.name, "kind": "missing", "caller": name,
                             "label": shown[name]})
    return findings


def _caller_label(user: Piece, target: Piece) -> str:
    """How a 'Called by' line names user: name() in the same file, module.name() from another, Class.method().

    Called by: audit_called_by().
    """
    if user.path == target.path or "." in user.name:
        return f"{user.name}()"
    return f"{Path(user.path).stem}.{user.name}()"


# A 'Called by' paragraph that is only a list: name(), module.name() or Class.method(), joined by commas and "and".
PURE_LIST_RE = re.compile(r"^\s*[\w\.]+\(\)(?:\s*(?:,|,?\s+and)\s+[\w\.]+\(\))*\s*\.?\s*$")


# A 'Called by' list longer than this is written as "N functions, e.g. ..." with the first few
# (the form tests/stress_15_5_0.py's readability check accepts for a widely used helper).
MAX_LISTED = 10


def fix_called_by(root: Path, findings: List[Dict[str, object]], width: int = 116) -> Tuple[int, List[str]]:
    """Rewrite the 'Called by' lines that are plain lists, from the findings; return (fixed, left for a person).

    A listed name that is not a caller is dropped and a missing caller is added at the end,
    in the form _caller_label() gives. A line with any prose in it ("when the window
    starts", "for play and queue") is left alone and returned, so a person can reword it.
    Called by: cmd_callers().
    """
    by_function: Dict[Tuple[str, str], List[Dict[str, object]]] = defaultdict(list)
    for item in findings:
        where = str(item["where"])
        by_function[(where.rsplit(":", 1)[0], where)].append(item)
    edits: Dict[str, List[Tuple[int, int, List[str]]]] = defaultdict(list)
    left: List[str] = []
    for (path, where), items in by_function.items():
        start, _, end = where.rsplit(":", 1)[1].partition("-")
        lines = (root / path).read_text(encoding="utf-8").splitlines()
        first, last = int(start) - 1, int(end or start) - 1
        at = next((n for n in range(first, last + 1) if "Called by:" in lines[n]), None)
        if at is None:
            left.append(where)
            continue
        stop = at
        closes = lines[at].split("Called by:", 1)[1].rstrip().endswith('"""')   # a docstring that ends on this line
        while not closes and stop + 1 <= last:
            nxt = lines[stop + 1].strip()
            if not nxt or nxt == '"""':
                break
            stop += 1
            if nxt.endswith('"""'):
                closes = True
                break
        para = " ".join(line.strip() for line in lines[at:stop + 1])
        listed = para.partition("Called by:")[2]
        ending = '"""' if listed.rstrip().endswith('"""') else ""
        listed = listed.rstrip()[:-3] if ending else listed
        if not PURE_LIST_RE.match(listed):
            left.append(f"{where}  {items[0]['function']}")
            continue
        drop = {str(i["caller"]) for i in items if i["kind"] == "not a caller"}
        tokens = [t for t in CALLER_NAME_RE.findall(listed) if t.split(".")[-1] not in drop]
        tokens = [f"{t}()" for t in tokens] + [str(i["label"]) for i in items if i["kind"] == "missing"]
        if not tokens:
            left.append(f"{where}  {items[0]['function']} (no caller left)")
            continue
        if len(tokens) > MAX_LISTED:
            tokens = [f"{len(tokens)} functions, e.g. {tokens[0]}"] + tokens[1:MAX_LISTED // 2]
        indent = lines[at][:len(lines[at]) - len(lines[at].lstrip())]
        if stop > at:
            indent = lines[at + 1][:len(lines[at + 1]) - len(lines[at + 1].lstrip())]
        prefix = lines[at].split("Called by:")[0]
        first_indent = prefix if prefix.strip() else indent
        text = "Called by: " + ", ".join(tokens) + "." + ending
        wrapped = textwrap.wrap(text, width=width, initial_indent=first_indent, subsequent_indent=indent,
                                break_long_words=False, break_on_hyphens=False)
        edits[path].append((at, stop, wrapped))
    fixed = 0
    for path, changes in edits.items():
        lines = (root / path).read_text(encoding="utf-8").splitlines(keepends=False)
        for at, stop, wrapped in sorted(changes, reverse=True):
            lines[at:stop + 1] = wrapped
            fixed += 1
        (root / path).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return fixed, left


def cmd_callers(index: Index, args: argparse.Namespace, root: Path) -> int:
    """callers: print the 'Called by' findings of audit_called_by().

    Called by: main().
    """
    findings = audit_called_by(index)
    if args.fix:
        fixed, left = fix_called_by(root, findings)
        print(f"rewrote {fixed} 'Called by' line(s); {len(left)} need a person (prose, or no caller left):")
        for where in left:
            print(f"  {where}")
        return 1 if left else 0
    if args.json:
        print(json.dumps(findings, indent=1))
    else:
        for item in findings:
            print(f"{item['where']}  {item['function']}: {item['kind']} {item['caller']}()")
        print(f"{len(findings)} finding(s)")
    return 1 if findings else 0


def _parser() -> argparse.ArgumentParser:
    """The command line: one subcommand per question.

    Called by: main().
    """
    parser = argparse.ArgumentParser(prog="project_index.py", description="Search the project and map its code.")
    parser.add_argument("--root", type=Path, default=None, help="the package folder (default: this file's parent's parent)")
    parser.add_argument("--all", action="store_true", help="also index the history and recordings (CHANGELOG, updates/, fixtures)")
    sub = parser.add_subparsers(dest="command", required=True)
    search = sub.add_parser("search", help="rank pieces by the words given")
    search.add_argument("query")
    search.add_argument("-n", "--limit", type=int, default=10)
    search.add_argument("--in", dest="within", default=None, help="only paths matching this pattern, e.g. 'ytmusic_gui/*'")
    search.add_argument("--json", action="store_true")
    for name, helptext in (("def", "where a name is defined"), ("refs", "every piece that uses a name")):
        cmd = sub.add_parser(name, help=helptext)
        cmd.add_argument("name")
        cmd.add_argument("--json", action="store_true")
    show = sub.add_parser("show", help="print one piece: FILE:NAME or FILE:LINE")
    show.add_argument("target")
    outline = sub.add_parser("outline", help="a file's pieces and their lines")
    outline.add_argument("path")
    mapper = sub.add_parser("map", help=f"write {CODEMAP}")
    mapper.add_argument("--check", action="store_true", help="only say whether it is up to date")
    callers = sub.add_parser("callers", help="check the 'Called by' lines against the code")
    callers.add_argument("--json", action="store_true")
    callers.add_argument("--fix", action="store_true", help="rewrite the lines that are plain lists")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Run one command and return its exit code.

    Called by: the __main__ block.
    """
    parser = _parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as stop:
        return 2 if stop.code else 0
    root = (args.root or Path(__file__).resolve().parent.parent).resolve()
    if not root.is_dir():
        print(f"not a folder: {root}", file=sys.stderr)
        return 2
    index = build_index(root, include_noisy=args.all)
    if args.command == "search":
        return cmd_search(index, args)
    if args.command == "def":
        return cmd_def(index, args)
    if args.command == "refs":
        return cmd_refs(index, args)
    if args.command == "show":
        return cmd_show(index, args)
    if args.command == "outline":
        return cmd_outline(index, args)
    if args.command == "map":
        return cmd_map(index, args, root)
    return cmd_callers(index, args, root)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:         # the output was piped into head or less, which stopped reading
        sys.stderr.close()
        sys.exit(0)
