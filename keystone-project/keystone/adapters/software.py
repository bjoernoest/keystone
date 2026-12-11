"""Software adapter: package manifest + internal call graph + coverage.

The adapter is deliberately conservative. It records direct calls it can resolve
with ``ast`` and runtime paths it observes. Dynamic imports/calls remain unknown,
so blast-radius results are "potentially affected under this model", never "safe".
"""
from __future__ import annotations

import ast
import builtins
import json
import re
from pathlib import Path

from ..graph import EvidenceGraph
from .base import AdapterManifest, conform

PYPROJECT_DEP = re.compile(r"^\s*[\"']([A-Za-z0-9_.-]+)")

MANIFEST = AdapterManifest(
    name="software-python",
    version="0.1.0",
    input="pyproject.toml + Python source + coverage JSON",
    parser_version="1",
    edge_types=("DEFINES", "CALLS", "DEPENDS_ON", "TESTS", "USES", "UNKNOWN_CALL"),
    node_kinds=("PackageVersion", "Module", "Function", "Test", "EntryPoint", "Unknown"),
    limitations=(
        "Only direct calls resolvable by ast are recorded.",
        "Dynamic dispatch, reflection and framework routing are unknown unless observed.",
        "A missing path means not reached by the model, not safe.",
    ),
)


@conform(MANIFEST)
def load_manifest(path: Path, graph: EvidenceGraph) -> dict[str, str]:
    """Read a simple pyproject.toml dependency list and return package->version."""
    try:
        import tomllib
    except ImportError:  # pragma: no cover
        import tomli as tomllib  # type: ignore
    data = tomllib.loads(path.read_text())
    deps = data.get("project", {}).get("dependencies", [])
    versions: dict[str, str] = {}
    for raw in deps:
        m = PYPROJECT_DEP.match(raw)
        if m:
            name = m.group(1)
            versions[name] = raw[len(m.group(1)):].strip() or "*"
    for name, constraint in versions.items():
        graph.add_node(f"pkg:{name}", "PackageVersion", name=name, constraint=constraint)
    return versions


def load_python_functions(path: Path, graph: EvidenceGraph, module_prefix: str = "") -> list[str]:
    """Add module/function nodes and direct CALLS edges for one Python file.

    Returns the function ids defined in the file. Only calls resolvable to a
    function defined in the same file or a prior import name are recorded.
    """
    tree = ast.parse(path.read_text())
    module = module_prefix + path.stem
    graph.add_node(f"mod:{module}", "Module", name=module, path=str(path))
    funcs: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            fid = f"fn:{module}.{node.name}"
            funcs[node.name] = fid
            graph.add_node(fid, "Function", name=node.name, module=module,
                           line=node.lineno, path=str(path))
            graph.add_edge(f"mod:{module}", "DEFINES", fid, observed=False,
                           evidence=f"{path.name}:{node.lineno}")
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        caller = funcs[node.name]
        for child in ast.walk(node):
            if not isinstance(child, ast.Call):
                continue
            callee_name = None
            if isinstance(child.func, ast.Name):
                callee_name = child.func.id
            elif isinstance(child.func, ast.Attribute):
                callee_name = child.func.attr
            if callee_name in funcs:
                graph.add_edge(caller, "CALLS", funcs[callee_name], observed=False,
                               evidence=f"{path.name}:{child.lineno}")
            elif callee_name and hasattr(builtins, callee_name):
                # Builtins are not dynamic dispatch; do not pollute unknown nodes.
                continue
            else:
                # Unknown dispatch is made explicit. The node records what we could not
                # resolve; it never gets silently mapped to a concrete function.
                label = callee_name or "<dynamic>"
                uid = f"unknown:{module}.{label}"
                graph.add_node(uid, "Unknown", name=label, module=module,
                               line=child.lineno, path=str(path),
                               unresolved=[f"{path.name}:{child.lineno}: {ast.unparse(child.func)}"])
                graph.add_edge(caller, "UNKNOWN_CALL", uid, observed=False,
                               evidence=f"{path.name}:{child.lineno}")
    return list(funcs.values())


def load_coverage(path: Path, graph: EvidenceGraph) -> None:
    """Mark static edges as observed from a coverage JSON report.

    coverage.py JSON files (``coverage json``) map file paths to executed line
    numbers. A static CALLS edge whose call-site line executed is marked observed.
    """
    data = json.loads(path.read_text())
    files = data.get("files", {})
    for edge in graph.edges("CALLS"):
        if edge.get("observed"):
            continue
        src = graph.get(edge["src"])
        file_key = src.get("path")
        if not file_key:
            continue
        lines = files.get(file_key, {}).get("executed_lines", [])
        evidence = edge.get("evidence", "")
        line = int(evidence.rsplit(":", 1)[-1]) if ":" in evidence else -1
        if line in lines:
            graph.add_edge(edge["src"], "CALLS", edge["dst"], observed=True,
                           evidence=edge.get("evidence"))


def add_test(graph: EvidenceGraph, test_id: str, name: str, calls: list[str],
             entry_points: list[str] | None = None) -> None:
    """Add a test node and its observed calls/entry-point links."""
    graph.add_node(f"test:{test_id}", "Test", name=name, test_id=test_id)
    for fn in calls:
        graph.add_edge(f"test:{test_id}", "CALLS", fn, observed=True, evidence=f"test:{test_id}")
    for ep in entry_points or []:
        graph.add_edge(f"test:{test_id}", "TESTS", ep, observed=True, evidence=f"test:{test_id}")


def add_entry_point(graph: EvidenceGraph, entry_id: str, name: str, calls: list[str]) -> None:
    graph.add_node(f"entry:{entry_id}", "EntryPoint", name=name, entry_id=entry_id)
    for fn in calls:
        graph.add_edge(f"entry:{entry_id}", "CALLS", fn, observed=False)