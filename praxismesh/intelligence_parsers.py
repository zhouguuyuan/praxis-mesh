"""Optional deterministic Tree-sitter JS/JSX/TS/TSX extraction without project-code execution.

Load optional dependencies only from interpreter installations, never the scanned project/current directory.
No copied third-party parsers or guessed TypeScript aliases/bundler/runtime resolution.
"""
from __future__ import annotations

import importlib.machinery
import importlib.metadata
import importlib.util
from pathlib import PurePosixPath
import posixpath
import site
import sys
import sysconfig
import time


_DIALECTS = {".js": "javascript", ".jsx": "javascript", ".mjs": "javascript", ".cjs": "javascript",
             ".ts": "typescript", ".mts": "typescript", ".cts": "typescript", ".tsx": "tsx"}
_DECLARATIONS = {
    "function_declaration": "function", "generator_function_declaration": "function",
    "function_signature": "function", "method_definition": "function", "method_signature": "function",
    "abstract_method_signature": "function", "class_declaration": "class", "abstract_class_declaration": "class",
    "interface_declaration": "interface", "type_alias_declaration": "type", "enum_declaration": "enum",
    "internal_module": "namespace",
}
_ALGORITHM = "1"


def _library_paths():
    paths = {sysconfig.get_path("purelib"), sysconfig.get_path("platlib"), site.getusersitepackages()}
    paths.update(site.getsitepackages())
    return sorted(path for path in paths if path)


def _installed(name):
    # sys.path may contain project cwd; normal import must not execute its tree_sitter.py.
    spec = importlib.machinery.PathFinder.find_spec(name, _library_paths())
    if spec is None or spec.loader is None:
        raise ImportError(f"Optional dependency {name} not installed")
    cached = sys.modules.get(name)
    if cached is not None:
        if getattr(getattr(cached, "__spec__", None), "origin", None) != spec.origin:
            raise ImportError(f"{name} loaded outside an installation directory; execution rejected")
        return cached
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


def _version(name):
    installed = next(iter(importlib.metadata.Distribution.discover(name=name, path=_library_paths())), None)
    return installed.version if installed is not None else "unknown"


def relative_targets(path, specifier, available):
    """Return source-evidenced relative dependency candidates, not claimed runtime resolution."""
    if (specifier not in {".", ".."} and not specifier.startswith(("./", "../"))
            or "\\" in specifier or "\x00" in specifier):
        return []
    base = posixpath.normpath(posixpath.join(posixpath.dirname(path), specifier))
    if base.startswith(("../", "/")) or base == "..":
        return []
    suffix = PurePosixPath(base).suffix
    extensions = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
    index = "index" if base == "." else base + "/index"
    if specifier.rsplit("/", 1)[-1] in {"", ".", ".."}:
        # These forms name a directory, so only its index file can match.
        candidates = {index + extension for extension in extensions}
        return sorted(candidate for candidate in candidates if candidate in available and candidate != path)
    candidates = {base}
    if suffix not in extensions:
        # A dotted name such as ./user.service is usually an extensionless import, not a file type.
        candidates.update(base + extension for extension in extensions)
        candidates.update(index + extension for extension in extensions)
    elif suffix in {".js", ".jsx", ".mjs", ".cjs"}:
        alternates = {".js": (".ts", ".tsx"), ".jsx": (".tsx",), ".mjs": (".mts",), ".cjs": (".cts",)}
        candidates.update(base[:-len(suffix)] + extension for extension in alternates[suffix])
    return sorted(candidate for candidate in candidates if candidate in available and candidate != path)


class SyntaxParsers:
    """One bounded parser set per scan; dependency installation/version changes invalidate the next scan’s cache."""

    def __init__(self):
        self._parsers = {}
        self._states = {}

    def revision(self, path):
        dialect = _DIALECTS.get(PurePosixPath(path).suffix.lower())
        if dialect is None:
            return "unsupported:1"
        self._load(dialect)
        return self._states[dialect]["revision"]

    def capabilities(self):
        return {key: dict(value) for key, value in self._states.items()}

    def _load(self, dialect):
        if dialect in self._states:
            return self._parsers.get(dialect)
        name = "tree_sitter_javascript" if dialect == "javascript" else "tree_sitter_typescript"
        try:
            if _version("tree-sitter") != "0.26.1":
                raise ImportError("Verified tree-sitter==0.26.1 required; older progress callbacks have a native crash defect")
            runtime = _installed("tree_sitter")
            grammar = _installed(name)
            factory = "language" if dialect == "javascript" else "language_tsx" if dialect == "tsx" else "language_typescript"
            parser = runtime.Parser(runtime.Language(getattr(grammar, factory)()))
            revision = f"tree-sitter:{dialect}:{_ALGORITHM}:{_version('tree-sitter')}:{_version(name.replace('_', '-'))}"
            self._parsers[dialect] = parser
            self._states[dialect] = {"status": "available", "parser": f"tree_sitter.{dialect}", "revision": revision}
            return parser
        except (ImportError, OSError, AttributeError, ValueError, TypeError) as exc:
            self._states[dialect] = {"status": "unavailable", "parser": None,
                                     "revision": f"tree-sitter:{dialect}:{_ALGORITHM}:unavailable",
                                     "reason": f"{type(exc).__name__}: {str(exc)[:300]}"}
            return None

    def parse(self, raw, path, limit):
        dialect = _DIALECTS.get(PurePosixPath(path).suffix.lower())
        parser = self._load(dialect) if dialect else None
        if parser is None:
            return {"status": "unsupported", "parser": None, "symbols": [], "imports": []}
        name = f"tree_sitter.{dialect}"
        try:
            raw.decode("utf-8")
        except UnicodeError:
            return {"status": "parse_error", "parser": name, "symbols": [], "imports": [],
                    "diagnostic": {"kind": "invalid_utf8"}}
        deadline = time.monotonic() + 0.5
        try:
            tree = parser.parse(lambda offset, point: raw[offset:offset + 4096],
                                progress_callback=lambda offset, has_error: time.monotonic() > deadline)
        except ValueError:
            parser.reset()
            timed_out = time.monotonic() > deadline
            return {"status": "partial" if timed_out else "parse_error", "parser": name,
                    "symbols": [], "imports": [],
                    "diagnostic": {"kind": "parse_timeout" if timed_out else "parser_error"}}
        if tree is None:
            parser.reset()
            return {"status": "partial", "parser": name, "symbols": [], "imports": [],
                    "diagnostic": {"kind": "parse_timeout"}}
        symbols, imports, seen = [], [], set()
        truncated = False
        visited, max_nodes = 0, min(128000, max(1024, limit * 64))

        def text(node):
            return raw[node.start_byte:node.end_byte].decode("utf-8") if node is not None else ""

        def source(node):
            value = text(node)
            # Use unescaped literals only; complex/dynamic expressions stay unknown, not regex guesses.
            if len(value) < 2 or len(value) > 2048 or value[0] not in "\"'" or value[-1] != value[0] or "\\" in value:
                return None
            return value[1:-1]

        def observe(node, prefix):
            kind = _DECLARATIONS.get(node.type)
            label = node.child_by_field_name("name") if kind else None
            if node.type in {"variable_declarator", "public_field_definition", "field_definition"}:
                value = node.child_by_field_name("value")
                if value is not None and value.type in {"arrow_function", "function_expression", "generator_function"}:
                    kind, label = "function", node.child_by_field_name("name")
            child_prefix = prefix
            if kind and label is not None and label.type in {"identifier", "type_identifier", "property_identifier"}:
                label_text = text(label)
                qualified = prefix + label_text
                key = kind, qualified
                if key not in seen:
                    seen.add(key)
                    row = {"name": qualified, "kind": kind, "line": node.start_point[0] + 1,
                           "end_line": node.end_point[0] + 1,
                           "source": {"path": path, "line": node.start_point[0] + 1}}
                    if kind == "function":
                        row["async"] = raw[node.start_byte:node.start_byte + 6] == b"async "
                    symbols.append(row)
                child_prefix = qualified + "."
            imported = None
            if node.type in {"import_statement", "export_statement", "import_require_clause"}:
                imported = node.child_by_field_name("source")
            elif node.type == "call_expression":
                function = node.child_by_field_name("function")
                if function is not None and (function.type == "import" or
                                             function.type == "identifier" and text(function) == "require"):
                    arguments = node.child_by_field_name("arguments")
                    if arguments is not None and arguments.named_child_count == 1:
                        imported = arguments.named_children[0]
            if imported is not None and imported.type == "string":
                module = source(imported)
                if module:
                    imports.append({"module": module, "level": 0, "names": [], "line": node.start_point[0] + 1,
                                    "syntax": node.type})
            return child_prefix

        cursor = tree.walk()
        prefixes = [""]
        while True:
            visited += 1
            if visited > max_nodes or time.monotonic() > deadline or len(symbols) + len(imports) >= limit:
                truncated = True
                break
            child_prefix = observe(cursor.node, prefixes[-1])
            if cursor.goto_first_child():
                prefixes.append(child_prefix)
                continue
            while not cursor.goto_next_sibling():
                if not cursor.goto_parent():
                    status = "parse_error" if tree.root_node.has_error else "analyzed"
                    return {"status": status, "parser": name, "symbols": symbols, "imports": imports,
                            "diagnostic": {"kind": "syntax_error"} if tree.root_node.has_error else None}
                prefixes.pop()
        return {"status": "partial" if truncated else "analyzed", "parser": name,
                "symbols": symbols, "imports": imports, "diagnostic": {"kind": "extraction_budget"}}
