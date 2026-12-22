"""Deterministic cross-file coherence checks for generated task deliverables."""

import ast
import json
import re
from pathlib import Path, PurePosixPath

FINDING_SCHEMA_VERSION = 1
PINNED_SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__"}


def _finding(code, severity, path, message, related_paths=None):
    return {
        "code": code,
        "severity": severity,
        "path": path,
        "message": message,
        "related_paths": sorted(set(related_paths or [])),
    }


def _safe_path(value):
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.replace("\\", "/")
    pure = PurePosixPath(raw)
    if pure.is_absolute() or any(part == ".." for part in raw.split("/")):
        return None
    parts = [part for part in pure.parts if part not in ("", ".")]
    if not parts:
        return None
    return PurePosixPath(*parts).as_posix()


def _inside(root, relative):
    base = Path(root).resolve()
    lexical = base / relative
    current = base
    for part in PurePosixPath(relative).parts:
        current = current / part
        if current.is_symlink():
            return None
    candidate = lexical.resolve(strict=False)
    try:
        candidate.relative_to(base)
    except ValueError:
        return None
    return candidate


def _python_symbols(tree):
    symbols = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            symbols.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    symbols.add(target.id)
    return symbols


def _module_candidates(root, module):
    parts = module.split(".")
    base = Path(root).joinpath(*parts)
    candidates = [base.with_suffix(".py"), base / "__init__.py"]
    return [item for item in candidates if item.is_file()]


def _check_python(path, content, root, known_paths, findings):
    try:
        tree = ast.parse(content, filename=path)
    except SyntaxError as exc:
        findings.append(_finding(
            "PYTHON_SYNTAX_ERROR", "error", path,
            f"Python syntax error at line {exc.lineno}: {exc.msg}",
        ))
        return

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                module = alias.name
                candidates = _module_candidates(root, module)
                if not candidates:
                    prefix = module.split(".")[0]
                    if any(item == prefix or item.startswith(prefix + "/") for item in known_paths):
                        findings.append(_finding(
                            "BROKEN_PYTHON_IMPORT", "error", path,
                            f"Local module '{module}' could not be resolved.",
                        ))
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                parent = Path(path).parent
                parts = list(parent.parts)
                if node.level > len(parts) + 1:
                    findings.append(_finding(
                        "BROKEN_PYTHON_IMPORT", "error", path,
                        f"Relative import '{'.' * node.level}{node.module or ''}' escapes package root.",
                    ))
                    continue
                parts = parts[:len(parts) - node.level + 1]
                if node.module:
                    parts.extend(node.module.split("."))
                module = ".".join(part for part in parts if part)
            else:
                module = node.module or ""
            candidates = _module_candidates(root, module) if module else []
            if not candidates:
                prefix = module.split(".")[0] if module else ""
                local = any(item == prefix or item.startswith(prefix + "/") for item in known_paths)
                if local:
                    findings.append(_finding(
                        "BROKEN_PYTHON_IMPORT", "error", path,
                        f"Local module '{module}' could not be resolved.",
                    ))
                continue
            target = candidates[0]
            target_rel = target.relative_to(Path(root).resolve()).as_posix()
            try:
                target_tree = ast.parse(target.read_text(encoding="utf-8"), filename=target_rel)
                symbols = _python_symbols(target_tree)
                if target.name == "__init__.py":
                    symbols.update(_python_symbols(target_tree))
                for alias in node.names:
                    if alias.name != "*" and alias.name not in symbols:
                        findings.append(_finding(
                            "MISSING_IMPORTED_SYMBOL", "error", path,
                            f"'{alias.name}' is not defined by local module '{module}'.",
                            [target_rel],
                        ))
            except (OSError, UnicodeError, SyntaxError):
                findings.append(_finding(
                    "UNREADABLE_IMPORT_TARGET", "error", path,
                    f"Could not inspect local import target '{target_rel}'.",
                    [target_rel],
                ))


def _check_javascript(path, content, root, known_paths, findings):
    patterns = [
        re.compile(r"""(?m)^\s*import\s+(?:[^'"]*?\s+from\s+)?['"]([^'"]+)['"]"""),
        re.compile(r"""(?m)^\s*export\s+[^'"]*?\s+from\s+['"]([^'"]+)['"]"""),
        re.compile(r"""require\(\s*['"]([^'"]+)['"]\s*\)"""),
        re.compile(r"""import\(\s*['"]([^'"]+)['"]\s*\)"""),
    ]
    for pattern in patterns:
        for match in pattern.finditer(content):
            specifier = match.group(1)
            if not specifier.startswith("."):
                continue
            parent = PurePosixPath(path).parent
            base = parent.joinpath(specifier)
            candidates = [
                base.as_posix(), base.with_suffix(".js").as_posix(),
                base.with_suffix(".mjs").as_posix(), base.with_suffix(".cjs").as_posix(),
                (base / "index.js").as_posix(), (base / "index.mjs").as_posix(),
                (base / "index.cjs").as_posix(),
            ]
            if not any(candidate in known_paths for candidate in candidates):
                findings.append(_finding(
                    "BROKEN_JAVASCRIPT_IMPORT", "error", path,
                    f"Relative module '{specifier}' could not be resolved.",
                ))

    named_import = re.compile(r"""import\s*\{([^}]+)\}\s*from\s*['"]([^'"]+)['"]""")
    for match in named_import.finditer(content):
        names, specifier = match.group(1), match.group(2)
        if not specifier.startswith("."):
            continue
        base = PurePosixPath(path).parent.joinpath(specifier)
        candidates = [
            base.as_posix(), base.with_suffix(".js").as_posix(),
            base.with_suffix(".mjs").as_posix(), base.with_suffix(".cjs").as_posix(),
            (base / "index.js").as_posix(), (base / "index.mjs").as_posix(),
            (base / "index.cjs").as_posix(),
        ]
        target = next((item for item in candidates if item in known_paths), None)
        if target is None:
            continue
        try:
            target_content = (Path(root) / target).read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        exports = set(re.findall(
            r"""\bexport\s+(?:default\s+)?(?:async\s+)?(?:function|class|const|let|var|interface|type|enum)\s+([A-Za-z_$][\w$]*)""",
            target_content,
        ))
        for group in re.findall(r"""\bexport\s*\{([^}]+)\}""", target_content):
            for item in group.split(","):
                exported = re.split(r"\s+as\s+", item.strip())[-1].strip()
                if exported:
                    exports.add(exported)
        for item in names.split(","):
            imported = re.split(r"\s+as\s+", item.strip())[0].strip()
            if imported and imported != "type" and imported not in exports:
                findings.append(_finding(
                    "MISSING_EXPORTED_SYMBOL", "error", path,
                    f"'{imported}' is imported from '{specifier}' but is not exported.",
                    [target],
                ))


def _check_json(path, content, root, known_paths, findings):
    try:
        document = json.loads(content)
    except json.JSONDecodeError as exc:
        findings.append(_finding(
            "INVALID_JSON", "error", path,
            f"Invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}",
        ))
        return
    if not isinstance(document, (dict, list)):
        return

    def visit(value):
        if isinstance(value, dict):
            ref = value.get("$ref")
            if isinstance(ref, str) and not ref.startswith("#"):
                file_part = ref.split("#", 1)[0]
                target = _safe_path((Path(path).parent / file_part).as_posix())
                if target is None or target not in known_paths:
                    findings.append(_finding(
                        "BROKEN_SCHEMA_REFERENCE", "error", path,
                        f"JSON Schema reference '{ref}' does not resolve to a repository file.",
                        [target] if target else [],
                    ))
                elif "#" in ref:
                    try:
                        target_doc = json.loads((Path(root) / target).read_text(encoding="utf-8"))
                        pointer = ref.split("#", 1)[1]
                        current = target_doc
                        for token in pointer.lstrip("/").split("/") if pointer else []:
                            token = token.replace("~1", "/").replace("~0", "~")
                            current = current[int(token)] if isinstance(current, list) else current[token]
                    except (OSError, UnicodeError, json.JSONDecodeError, KeyError, IndexError, ValueError, TypeError):
                        findings.append(_finding(
                            "BROKEN_SCHEMA_REFERENCE", "error", path,
                            f"JSON Schema reference '{ref}' points to a missing JSON pointer.",
                            [target],
                        ))
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(document)


def _check_incomplete(path, content, findings):
    markers = [
        (re.compile(r"(?im)(?:^|[ \t])(?:#|//|/\*|\*|<!--|;)[ \t]*(?:TODO|FIXME|XXX)\b"), "UNRESOLVED_MARKER",
         "Unresolved TODO/FIXME/XXX marker remains in a deliverable."),
        (re.compile(r"\bNotImplementedError\b"), "NOT_IMPLEMENTED",
         "NotImplementedError remains in a deliverable."),
        (re.compile(r"""(?i)\bthrow\s+new\s+Error\(\s*['"][^'"]*(?:todo|not implemented|placeholder)[^'"]*['"]\s*\)"""),
         "PLACEHOLDER_IMPLEMENTATION", "A placeholder JavaScript implementation remains."),
    ]
    for pattern, code, message in markers:
        if pattern.search(content):
            findings.append(_finding(code, "error", path, message))


def check_coherence(state, root="."):
    """Inspect task deliverables and dependency graph; return a stable structured report."""
    root_path = Path(root).resolve()
    findings = []
    steps = state.get("steps", [])
    if not isinstance(steps, list):
        steps = []
        findings.append(_finding("INVALID_PLAN", "error", "", "Task steps must be a list."))

    by_id = {}
    planned_paths = {}
    for step in steps:
        if not isinstance(step, dict):
            findings.append(_finding("INVALID_PLAN_STEP", "error", "", "A plan step is not an object."))
            continue
        step_id = str(step.get("id"))
        if step_id in by_id:
            findings.append(_finding("DUPLICATE_STEP_ID", "error", "", f"Duplicate step ID '{step_id}'."))
        by_id[step_id] = step
        target = _safe_path(step.get("target_file"))
        if target is None:
            findings.append(_finding("UNSAFE_TARGET_PATH", "error", str(step.get("target_file", "")),
                                     "Planned target path is unsafe or invalid."))
            continue
        planned_paths.setdefault(target, []).append(step_id)
        deps = step.get("depends_on", [])
        if not isinstance(deps, list):
            findings.append(_finding("INVALID_DEPENDENCIES", "error", target,
                                     "depends_on must be a list of step IDs."))
            continue
        for dependency in deps:
            dep_id = str(dependency)
            if dep_id not in by_id and not any(str(item.get("id")) == dep_id for item in steps if isinstance(item, dict)):
                findings.append(_finding("MISSING_DEPENDENCY", "error", target,
                                         f"Dependency step '{dep_id}' does not exist."))
            elif dep_id == step_id:
                findings.append(_finding("CYCLIC_DEPENDENCY", "error", target,
                                         "A step cannot depend on itself."))
            else:
                dep = next((item for item in steps if isinstance(item, dict) and str(item.get("id")) == dep_id), None)
                if dep is not None and not dep.get("done"):
                    findings.append(_finding("INCOMPLETE_DEPENDENCY", "error", target,
                                             f"Dependency step '{dep_id}' is not complete.",
                                             [str(dep.get("target_file", ""))]))

    # Detect dependency cycles independently of declaration order.
    graph = {
        str(step.get("id")): [str(item) for item in step.get("depends_on", [])]
        for step in steps if isinstance(step, dict) and isinstance(step.get("depends_on", []), list)
    }
    visiting, visited = set(), set()
    reported_cycles = set()

    def visit_dependency(step_id, trail):
        if step_id in visiting:
            cycle = tuple(sorted(set(trail[trail.index(step_id):] if step_id in trail else trail)))
            if cycle and cycle not in reported_cycles:
                reported_cycles.add(cycle)
                findings.append(_finding(
                    "CYCLIC_DEPENDENCY", "error", "",
                    "Dependency cycle detected among steps: " + ", ".join(cycle) + ".",
                ))
            return
        if step_id in visited:
            return
        visiting.add(step_id)
        for dependency in graph.get(step_id, []):
            if dependency in graph:
                visit_dependency(dependency, trail + [dependency])
        visiting.discard(step_id)
        visited.add(step_id)

    for step_id in graph:
        visit_dependency(step_id, [step_id])

    deliverables = set()
    for target in planned_paths:
        candidate = _inside(root_path, target)
        if candidate is None or candidate.is_symlink():
            findings.append(_finding("UNSAFE_GENERATED_PATH", "error", target,
                                     "Generated path resolves outside the repository or is a symlink."))
            continue
        if not candidate.is_file():
            findings.append(_finding("MISSING_GENERATED_FILE", "error", target,
                                     "Planned deliverable file is missing."))
            continue
        deliverables.add(target)

    known_paths = set()
    for path in root_path.rglob("*"):
        if not path.is_file() or any(part in PINNED_SKIP_DIRS for part in path.parts):
            continue
        try:
            relative = path.relative_to(root_path).as_posix()
        except ValueError:
            continue
        if not path.is_symlink():
            known_paths.add(relative)

    for path in sorted(deliverables):
        candidate = _inside(root_path, path)
        try:
            content = candidate.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            findings.append(_finding("UNREADABLE_DELIVERABLE", "error", path,
                                     "Deliverable cannot be read as UTF-8 text."))
            continue
        suffix = candidate.suffix.lower()
        if suffix == ".py":
            _check_python(path, content, root_path, known_paths, findings)
        elif suffix in {".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx"}:
            _check_javascript(path, content, root_path, known_paths, findings)
        elif suffix == ".json":
            _check_json(path, content, root_path, known_paths, findings)
        _check_incomplete(path, content, findings)

    findings.sort(key=lambda item: (item["severity"], item["code"], item["path"], item["message"]))
    errors = sum(item["severity"] == "error" for item in findings)
    warnings = sum(item["severity"] == "warning" for item in findings)
    return {
        "schema_version": FINDING_SCHEMA_VERSION,
        "passed": errors == 0,
        "summary": {
            "files_checked": len(deliverables),
            "errors": errors,
            "warnings": warnings,
            "findings": len(findings),
        },
        "findings": findings,
    }
