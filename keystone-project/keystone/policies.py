"""Versioned domain policies for evidence analytics.

Independence is not a universal fact. A shared method may or may not break
independence depending on the question. These presets make those assumptions
explicit, named, and sensitivity-testable.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

from .analytics import Policy


@dataclass(frozen=True)
class Preset:
    name: str
    version: int
    description: str
    policy: Policy

    def as_dict(self) -> dict:
        return {"name": self.name, "version": self.version, "description": self.description,
                "policy": self.policy.__dict__}


SCIENCE_STRICT = Preset(
    "science-strict", 2,
    "Methods are the roots: studies that share a method share one line of evidence.",
    Policy(support_edges=("SUPPORTED_BY", "REPLICATES"),
           ancestry_edges=("DERIVES_FROM", "USES", "USES_METHOD", "USES_DATASET"),
           root_kinds=("Method",),
           target_kinds=("Claim",),
           sensitivity=()),
)

SCIENCE_REPLICATION = Preset(
    "science-replication", 2,
    "Datasets are the roots: a shared method does not collapse independence; shared data does.",
    Policy(support_edges=("SUPPORTED_BY", "REPLICATES"),
           ancestry_edges=("DERIVES_FROM", "USES_DATASET"),
           root_kinds=("Dataset",),
           target_kinds=("Claim",),
           sensitivity=()),
)

SOFTWARE_PACKAGE = Preset(
    "software-package", 1,
    "Package-version roots; tests and entry points are the protected targets.",
    Policy(support_edges=("DEPENDS_ON", "USES", "IMPORTS"),
           ancestry_edges=("DEPENDS_ON", "USES", "IMPORTS"),
           root_kinds=("PackageVersion",),
           target_kinds=("EntryPoint", "Test"),
           sensitivity=()),
)

SOFTWARE_RUNTIME = Preset(
    "software-runtime", 1,
    "Only runtime-observed paths count toward independence.",
    Policy(support_edges=("CALLS", "DEPENDS_ON", "USES"),
           ancestry_edges=("CALLS", "DEPENDS_ON", "USES"),
           root_kinds=("PackageVersion",),
           target_kinds=("EntryPoint", "Test"),
           observed_only=True,
           sensitivity=()),
)

AGENT_TRACE = Preset(
    "agent-trace", 1,
    "Every root tool call is a potential shared origin; memory/reasoning is not independent.",
    Policy(support_edges=("SUPPORTED_BY", "DERIVES_FROM"),
           ancestry_edges=("DERIVES_FROM",),
           root_kinds=("ToolCall", "Source"),
           target_kinds=("Claim",),
           sensitivity=()),
)

PRESETS = {p.name: p for p in (SCIENCE_STRICT, SCIENCE_REPLICATION, SOFTWARE_PACKAGE,
                              SOFTWARE_RUNTIME, AGENT_TRACE)}


def preset(name: str) -> Policy:
    p = PRESETS[name]
    policy = replace(p.policy)
    policy.preset_name = p.name
    policy.preset_version = p.version
    return policy


def sensitivity_range(graph, target: str, policies: list[Policy], exclude: str | None = None) -> dict:
    """Run independence under several policies and report the range, not one number."""
    from .analytics import independent_support
    runs = []
    for p in policies:
        ind = independent_support(graph, target, p, exclude=exclude)
        runs.append({"lines": ind.lines, "roots": ind.roots, "note": ind.note,
                     "policy": {"support": p.support_edges, "ancestry": p.ancestry_edges,
                                "roots": p.root_kinds, "observed_only": p.observed_only}})
    counts = [r["lines"] for r in runs]
    return {"target": target, "min": min(counts), "max": max(counts),
            "runs": runs, "interpretation": "structural metric under the declared policies; not truth"}
