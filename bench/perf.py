"""NFR-7: `check` plus propagation on a 10,000-node synthetic graph (target: under 5 s).

The graph is bulk-loaded with Cypher (same labels, properties and edges the API
creates), then one source file changes and `check` runs. A second run
contradicts an assumption, which reopens done work.

Run: python bench/perf.py [--nodes 10000]
"""
from __future__ import annotations

import argparse
import random
import sys
import tempfile
import time
from pathlib import Path

from plumbline import Plumbline
from plumbline.sources import digest


def build(rx: Plumbline, root: Path, n: int, seed: int = 3) -> dict:
    """Source -> facts -> assumptions -> decisions -> tasks, about n nodes in total."""
    rng = random.Random(seed)
    (root / "spec.md").write_text("v1")
    n_f, n_a, n_d = n // 20, n // 10, n * 3 // 10
    n_t = n - n_f - n_a - n_d - 1
    q = rx.store.q
    t0 = rx.clock()
    q("CREATE (:R:Source {id: 'src-0', kind: 'file', ref: 'spec.md', hash: $h, checked_at: $t, created_at: $t})",
      h=digest("v1"), t=t0)
    # a second source keeps most of the graph outside the change
    (root / "other.md").write_text("v1")
    q("CREATE (:R:Source {id: 'src-1', kind: 'file', ref: 'other.md', hash: $h, checked_at: $t, created_at: $t})",
      h=digest("v1"), t=t0)

    def nodes(label, prefix, count, props):
        q(f"UNWIND range(0, $n - 1) AS i CREATE (x:R:{label}) SET x = $p, x.id = $prefix + toString(i), "
          "x.text = $prefix + ' ' + toString(i)", n=count, p={**props, "created_at": t0}, prefix=prefix)

    nodes("Fact", "f-", n_f, {"status": "valid"})
    nodes("Assumption", "a-", n_a, {"status": "valid"})
    nodes("Decision", "d-", n_d, {"status": "valid"})
    nodes("Task", "t-", n_t, {"status": "done", "redo": False, "rework": 0, "at_risk": False})

    def edges(rel, pairs):
        for i in range(0, len(pairs), 5000):
            q(f"UNWIND $e AS e MATCH (a:R {{id: e[0]}}), (b:R {{id: e[1]}}) CREATE (a)-[:{rel}]->(b)",
              e=pairs[i:i + 5000])

    # 10% of facts come from the changing source
    edges("FROM", [(f"f-{i}", "src-0" if i < n_f // 10 else "src-1") for i in range(n_f)])
    edges("SUPPORTED_BY", [(f"a-{i}", f"f-{rng.randrange(n_f)}") for i in range(n_a)])
    edges("RESTS_ON", [(f"d-{i}", f"a-{rng.randrange(n_a)}") for i in range(n_d)]
          + [(f"d-{i}", f"d-{rng.randrange(i)}") for i in range(1, n_d) if rng.random() < 0.3])
    edges("IMPLEMENTS", [(f"t-{i}", f"d-{rng.randrange(n_d)}") for i in range(n_t)])
    edges("DEPENDS_ON", [(f"t-{i}", f"t-{rng.randrange(i)}") for i in range(1, n_t) if rng.random() < 0.2])
    q("MATCH (m:Meta) SET m.seq = $s", s=n * 10)
    return {"facts": n_f, "assumptions": n_a, "decisions": n_d, "tasks": n_t}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--nodes", type=int, default=10_000)
    args = ap.parse_args(argv)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        rx = Plumbline(str(root / "perf.rl"), root=root)
        t = time.perf_counter()
        sizes = build(rx, root, args.nodes)
        total = rx.store.q("MATCH (n:R) RETURN count(n) AS c")[0]["c"]
        print(f"built {total} nodes {sizes} in {time.perf_counter() - t:.1f}s")

        (root / "spec.md").write_text("v2")
        t = time.perf_counter()
        rep = rx.check()
        dt_check = time.perf_counter() - t
        print(f"check: {len(rep['stale'])} stale, {len(rep['at_risk'])} at risk in {dt_check:.2f}s")

        target = rx.store.q("MATCH (a:Assumption)<-[:RESTS_ON]-() RETURN a.id AS id, count(*) AS c "
                            "ORDER BY c DESC LIMIT 1")[0]["id"]
        t = time.perf_counter()
        res = rx.verify(target, False)
        dt_contra = time.perf_counter() - t
        print(f"contradict {target}: {len(res['invalidated'])} invalid, {len(res['reopened'])} reopened "
              f"in {dt_contra:.2f}s")
        rx.close()
    ok = dt_check < 5 and dt_contra < 5
    print("NFR-7", "met" if ok else "NOT met", "(target: under 5 s each)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
