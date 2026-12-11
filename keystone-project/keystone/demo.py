"""The two-minute Keystone demo, scripted and deterministic.

Three planted cases:
1. Echo chamber: five citations, one shared dataset.
2. Keystone: one method supports three claims.
3. Software blast radius: one package change reaches only two tests.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import Policy, blast_radius, independent_support, keystones
from .fixtures import keystone_fixture, science_echo, software_blast


def run(say=print) -> dict:
    say("Keystone: agents should know how much of their evidence is independent.")
    say("")
    say("1. ECHO CHAMBER")
    g = science_echo()
    ind = independent_support(g, "C2", Policy(root_kinds=("Dataset",), support_edges=("SUPPORTED_BY",),
                                              ancestry_edges=("DERIVES_FROM",)))
    say(f"   {ind.citation_count} papers support C2. Independent lines: {ind.lines}.")
    say(f"   Roots: {', '.join(ind.roots)}. Five of the seven share dataset H.")
    assert ind.citation_count == 7 and ind.lines == 3
    say("")
    say("2. KEYSTONE")
    kg = keystone_fixture()
    ranked = keystones(kg, targets=["C1", "C2", "C3"],
                       policy=Policy(root_kinds=("Paper",), support_edges=("SUPPORTED_BY", "USES"),
                                     ancestry_edges=("DERIVES_FROM",)))
    top = ranked[0]
    say(f"   {top.node} ({top.text}) is the keystone: removing it costs {top.support_lost} "
        f"independent support lines across {top.targets_affected} claims.")
    assert top.node == "M"
    say("")
    say("3. SOFTWARE BLAST RADIUS")
    sg = software_blast()
    br = blast_radius(sg, "pkg:httpcore", target_kinds=("EntryPoint", "Test"))
    say(f"   httpcore changed. Reachable: {', '.join(br.reachable)}.")
    say(f"   Affected tests: {', '.join(t for t in br.targets if t.startswith('test:'))}.")
    say(f"   Unaffected: test:date (parse_date is not reachable from httpcore).")
    say(f"   Rerun order: {' -> '.join(br.rerun_order)}")
    assert set(br.targets) == {"fn:invoice_sync", "test:invoice"}
    say("")
    say("All three checks passed. The numbers come from graph structure, not an LLM.")
    return {"echo": ind.as_dict(), "keystone": top.as_dict(), "blast_radius": br.as_dict()}


if __name__ == "__main__":
    run()
