"""Keystone CLI."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import EvidenceGraph, Policy, blast_radius, independent_support, keystones


def _open(args) -> EvidenceGraph:
    return EvidenceGraph(args.store)


def _print(data, text: str | None = None, as_json: bool = False) -> None:
    if as_json or text is None:
        print(json.dumps(data, indent=2, default=str))
    else:
        print(text)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="keystone", description="Structural evidence analytics.")
    p.add_argument("--store", default="keystone.rl")
    p.add_argument("--json", action="store_true")
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("demo", help="run the deterministic evidence analytics demo")
    sp.set_defaults(fn=cmd_demo)

    sp = sub.add_parser("seed", help="populate --store with the bee-decline example (research + code)")
    sp.add_argument("--example", choices=("research", "blast"), default="research",
                    help="research: bee-decline evidence + code; blast: orders-service blast radius")
    sp.add_argument("--force", action="store_true", help="overwrite an existing store file")
    sp.set_defaults(fn=cmd_seed)

    sp = sub.add_parser("ingest-repo", help="build a blast-radius graph from a Python repo (calls, tests, pip packages)")
    sp.add_argument("path", nargs="?", default=".")
    sp.add_argument("--force", action="store_true", help="overwrite an existing store file")
    sp.set_defaults(fn=cmd_ingest_repo)

    sp = sub.add_parser("ingest-plumbline", help="rebuild a Plumbline store as an evidence graph in --store")
    sp.add_argument("plumbline", help="path to the Plumbline .rl file")
    sp.add_argument("--surviving", action="store_true", help="leave out stale/contradicted evidence")
    sp.add_argument("--force", action="store_true", help="overwrite an existing store file")
    sp.set_defaults(fn=cmd_ingest_plumbline)

    sp = sub.add_parser("weak", help="find Plumbline beliefs with too little independent support")
    sp.add_argument("plumbline", help="path to the Plumbline .rl file")
    sp.add_argument("--min-lines", type=int, default=2, help="fewer independent lines than this is weak")
    sp.add_argument("--push", action="store_true", help="file a Plumbline Question for each weak belief")
    sp.add_argument("--block", action="store_true", help="with --push, block the tasks that rest on it")
    sp.set_defaults(fn=cmd_weak)

    sp = sub.add_parser("blast", help="reachable dependents of a changed node")
    sp.add_argument("id")
    sp.add_argument("--target-kind", action="append", default=[])
    sp.set_defaults(fn=lambda a: cmd_blast(a))

    sp = sub.add_parser("independent", help="independent support lines of a node")
    sp.add_argument("id")
    sp.add_argument("--root-kind", action="append", default=[])
    sp.add_argument("--support-edge", action="append", default=[])
    sp.add_argument("--ancestry-edge", action="append", default=[])
    sp.set_defaults(fn=lambda a: cmd_independent(a))

    sp = sub.add_parser("keystones", help="nodes whose removal loses the most support")
    sp.add_argument("--target-kind", action="append", default=[])
    sp.add_argument("--candidate-kind", action="append", default=[])
    sp.add_argument("-n", type=int, default=10)
    sp.set_defaults(fn=lambda a: cmd_keystones(a))

    sp = sub.add_parser("view", help="write the interactive graph viewer")
    sp.add_argument("-o", "--output", default="keystone-viewer.html")
    sp.set_defaults(fn=lambda a: cmd_view(a))

    sp = sub.add_parser("validate", help="cross-check Relate traversal against Python traversal")
    sp.add_argument("--synthetic", action="store_true", help="validate a synthetic graph instead of --store")
    sp.set_defaults(fn=lambda a: cmd_validate(a))

    sp = sub.add_parser("export", help="dump the graph as JSON")
    sp.add_argument("-o", "--output")
    sp.set_defaults(fn=lambda a: cmd_export(a))

    args = p.parse_args(argv)
    return args.fn(args) or 0


def cmd_demo(args):
    from .demo import run
    if args.json:
        result = run(say=lambda _: None)
        print(json.dumps(result, indent=2, default=str))
    else:
        run()
    return 0


def cmd_seed(args):
    from .example import build, build_blast
    store = Path(args.store)
    if store.exists():
        if not args.force:
            print(f"{store} already exists; use --force to overwrite", file=sys.stderr)
            return 1
        store.unlink()
    g = (build_blast if args.example == "blast" else build)(str(store))
    try:
        n, e = len(g.nodes()), len(g.edges())
    finally:
        g.close()
    print(f"wrote {n} nodes and {e} edges to {store}")
    if args.example == "blast":
        print(f"try: keystone --store {store} blast pkg:httpcore")
        print(f"     keystone --store {store} blast pkg:sqlalchemy")
        return 0
    print(f"try: keystone --store {store} independent C1")
    print(f"     keystone --store {store} keystones --candidate-kind Method --candidate-kind Dataset")
    print(f"     keystone --store {store} blast pkg:statsmodels")
    return 0


def _fresh(args) -> Path | None:
    store = Path(args.store)
    if store.exists():
        if not args.force:
            print(f"{store} already exists; use --force to overwrite", file=sys.stderr)
            return None
        store.unlink()
    return store


def cmd_ingest_repo(args):
    from .ingest_repo import ingest_repo
    store = _fresh(args)
    if store is None:
        return 1
    g = EvidenceGraph(str(store), root=args.path)
    try:
        ingest_repo(args.path, g)
        from collections import Counter
        kinds = Counter(n["kind"] for n in g.nodes())
    finally:
        g.close()
    print(f"wrote {sum(kinds.values())} nodes to {store}: " + ", ".join(f"{v} {k}" for k, v in sorted(kinds.items())))
    print(f"try: keystone --store {store} blast <pkg:name | mod:module | fn:module.function>")
    return 0


def cmd_ingest_plumbline(args):
    from .bridge import ingest_plumbline
    store = _fresh(args)
    if store is None:
        return 1
    g = EvidenceGraph(str(store))
    try:
        ingest_plumbline(args.plumbline, surviving=args.surviving, into=g)
        n, e = len(g.nodes()), len(g.edges())
    finally:
        g.close()
    print(f"wrote {n} nodes and {e} edges to {store}")
    print(f"try: keystone --store {store} independent <a-N or d-N> --root-kind Source --root-kind Origin "
          "--support-edge SUPPORTED_BY --ancestry-edge DERIVES_FROM")
    return 0


def cmd_weak(args):
    from .bridge import push, weak_support
    signals = weak_support(args.plumbline, min_lines=args.min_lines)
    made = push(args.plumbline, signals, block=args.block) if args.push else []
    if args.json:
        print(json.dumps({"signals": [s.as_dict() for s in signals], "questions": made}, indent=2))
        return 0
    if not signals:
        print(f"no weak support: every belief has at least {args.min_lines} independent lines")
        return 0
    for s in signals:
        print(f"{s.severity:<11} {s.node:<6} {s.lines}/{s.lines_declared} lines  {s.citations} cites  "
              f"{s.exposure} depend  {s.text[:60]}")
    if args.push:
        print(f"filed {len(made)} question(s) in {args.plumbline}" + (" (blocking tasks)" if args.block else ""))
    else:
        print("add --push to file these as Plumbline questions")
    return 0


def _policy(args, default_roots=(), default_support=(), default_ancestry=()):
    return Policy(
        root_kinds=tuple(args.root_kind) if getattr(args, "root_kind", None) else default_roots,
        support_edges=tuple(args.support_edge) if getattr(args, "support_edge", None) else default_support,
        ancestry_edges=tuple(args.ancestry_edge) if getattr(args, "ancestry_edge", None) else default_ancestry,
    )


def cmd_blast(args):
    g = _open(args)
    try:
        br = blast_radius(g, args.id, target_kinds=tuple(args.target_kind) or ("EntryPoint", "Test"))
        _print(br.as_dict(), f"reachable: {', '.join(br.reachable)}\ntargets: {', '.join(br.targets)}\n"
                             f"rerun: {' -> '.join(br.rerun_order)}", args.json)
    finally:
        g.close()


def cmd_independent(args):
    g = _open(args)
    try:
        ind = independent_support(g, args.id, _policy(args, ("Dataset", "Paper", "Method", "PackageVersion"),
                                                      ("SUPPORTED_BY", "USES", "CALLS", "DEPENDS_ON"),
                                                      ("DERIVES_FROM", "USES", "DEPENDS_ON")))
        _print(ind.as_dict(), f"{args.id}: {ind.lines} independent lines from {ind.citation_count} support edges\n"
                              f"roots: {', '.join(ind.roots)}", args.json)
    finally:
        g.close()


def cmd_keystones(args):
    g = _open(args)
    try:
        targets = [n["id"] for n in g.nodes() if n["kind"] in (args.target_kind or ("Claim", "EntryPoint", "Test"))]
        candidates = [n["id"] for n in g.nodes()
                      if not args.candidate_kind or n["kind"] in args.candidate_kind]
        ranked = keystones(g, targets=targets, candidates=candidates,
                           policy=_policy(args, ("Dataset", "Paper", "Method", "PackageVersion"),
                                          ("SUPPORTED_BY", "USES", "CALLS", "DEPENDS_ON"),
                                          ("DERIVES_FROM", "USES", "DEPENDS_ON")), limit=args.n)
        _print([r.as_dict() for r in ranked],
               "\n".join(f"{r.support_lost:>3} lost / {r.targets_affected} targets  {r.node} {r.text}"
                        for r in ranked) or "no keystones", args.json)
    finally:
        g.close()


def cmd_view(args):
    from .viewer import write
    out = write(args.output)
    print(f"wrote {out} — open it in a browser")
    return 0


def cmd_validate(args):
    from .validate import synthetic, validate
    if args.synthetic:
        result = synthetic()
    else:
        g = _open(args)
        try:
            result = validate(g)
        finally:
            g.close()
    _print(result.as_dict(), f"{result.checks} checks, {'ok' if result.ok else 'FAILED'}",
           as_json=args.json)
    return 0 if result.ok else 1


def cmd_export(args):
    g = _open(args)
    try:
        data = g.export()
        out = json.dumps(data, indent=2, default=str)
        if args.output:
            Path(args.output).write_text(out)
            print(f"wrote {len(data['nodes'])} nodes and {len(data['edges'])} edges to {args.output}")
        else:
            print(out)
    finally:
        g.close()


if __name__ == "__main__":
    sys.exit(main())
