"""Command line interface: `plumbline <command>`.

Every command prints a short human-readable summary, or JSON with --json.
The store path comes from --store, then $PLUMBLINE_STORE, then ./plumbline.rl.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

EXIT_LOCKED = 5


def _open(args):
    from . import Plumbline

    return Plumbline(args.store, root=args.root, read_only=args.read_only)


def _print(args, data: Any, text: str | None = None) -> None:
    if args.json or text is None:
        print(json.dumps(data, indent=2, default=str))
    else:
        print(text)


def _fmt_node(n: dict) -> str:
    label = n.get("label", "")
    if label == "Source":
        return f"{n['id']:<8} Source      {n.get('kind')}: {n.get('ref')}"
    extra = " (at risk)" if n.get("at_risk") else ""
    return f"{n['id']:<8} {label:<11} [{n.get('status')}{extra}] {n.get('text')}"


# ---------------------------------------------------------------------- commands
def cmd_init(args, rx):
    _print(args, {"store": str(Path(args.store).resolve())}, f"Initialised Plumbline store at {args.store}")


def cmd_remember(args, rx):
    from . import PlumblineError
    if (args.quote or args.symbol) and len(args.from_) + len(args.url) != 1:
        raise PlumblineError("--quote and --symbol need exactly one --from or --url")
    if args.symbol and args.url:
        raise PlumblineError("--symbol needs a Python file")
    sources = [rx.file(p, args.origin, args.quote, args.symbol) for p in args.from_] + \
        [rx.url(u, args.origin, args.quote) for u in args.url] + \
        [rx.user(s) for s in args.user] + list(args.derived)
    fid = rx.remember(args.text, sources, args.agent, confidence=args.confidence)
    _print(args, {"id": fid}, f"Remembered {fid}: {args.text}")


def cmd_recall(args, rx):
    hits = rx.recall(args.query, args.limit, args.kind or None)
    lines = []
    for h in hits:
        srcs = ", ".join(f"{s['kind']}:{s['ref']}" for s in h["sources"]) or "no source"
        if h.get("kind") in ("Note", "Question", "Handoff"):
            about = h.get("about")
            about = ", ".join(about) if isinstance(about, list) else (about or "")
            srcs = f"by {h.get('by') or 'someone'}" + (f", about {about}" if about else "")
        elif h.get("kind", "Fact") not in ("Fact", "Lesson"):
            srcs = ", ".join(r["id"] for r in h.get("rests_on", [])) or "nothing"
        lines.append(f"{h['id']:<8} {h.get('kind', 'Fact'):<10} [{h.get('status') or '-'}] {h['text']}  <- {srcs}")
        if h.get("warning"):
            lines.append(f"         ! {h['warning']}")
    _print(args, hits, "\n".join(lines) or "No matching memories.")


def cmd_check(args, rx):
    rep = rx.check()
    stale = rx.store.q("MATCH (n) WHERE (n:Fact OR n:Assumption) AND n.status = 'stale' "
                       "OPTIONAL MATCH (n)-[:FROM]->(s:Source) "
                       "RETURN n.id AS id, n.text AS text, collect(s.ref) AS refs ORDER BY id")
    rep["still_stale"] = [r["id"] for r in stale]
    if not rep["changed_sources"]:
        text = "All sources unchanged."
        if rep.get("unreachable"):
            text += f" ({len(rep['unreachable'])} unreachable, left as they were: {', '.join(rep['unreachable'])})"
    else:
        text = (f"{len(rep['changed_sources'])} source(s) changed: {', '.join(rep['changed_sources'])}\n"
                f"  now stale:   {', '.join(rep['stale']) or '-'}\n"
                f"  now at risk: {', '.join(rep['at_risk']) or '-'}\n"
                "Nothing was reopened.")
        if rep.get("unreachable"):
            text += f"\n{len(rep['unreachable'])} unreachable, left as they were: {', '.join(rep['unreachable'])}"
        if rep.get("kept"):
            text += f"\n  still valid: {', '.join(rep['kept'])} (the part they rest on did not change)"
    if stale:
        text += "\nStale memories (re-read the source, then `plumbline verify <id> --true/--false`):"
        for r in stale:
            refs = ", ".join(x for x in r["refs"] if x) or "derived"
            text += f"\n  {r['id']}: {r['text']}  [{refs}]"
    _print(args, rep, text)
    if args.fail_on_stale and rx.store.q("MATCH (f:Fact {status: 'stale'}) RETURN f.id AS id LIMIT 1"):
        return 1


def cmd_verify(args, rx):
    res = rx.verify(args.id, args.still_true, args.note, args.agent, args.confidence)
    if args.still_true:
        text = f"{args.id} re-confirmed. Cleared: {', '.join(res['cleared']) or '-'}"
    elif "reopened" in res:
        text = (f"{args.id} contradicted.\n  invalidated: {', '.join(res['invalidated']) or '-'}\n"
                f"  reopened:    {', '.join(res['reopened']) or '-'}")
    else:
        text = f"{args.id} contradicted. Now stale: {', '.join(res['stale']) or '-'}"
    _print(args, res, text)


def cmd_why(args, rx):
    w = rx.why(args.id)
    lines = [f"Why {args.id}:", ""]
    lines += ["  " + _fmt_node(n) for n in w["chain"]]
    lines += ["", "  Dependencies:"] + [f"    {e['from']} -{e['type']}-> {e['to']}" for e in w["edges"]]
    if w["history"]:
        lines += ["", "  History (newest first):"]
        for h in w["history"][: args.history]:
            cause = f" because of {h['cause']}" if h.get("cause") else ""
            lines.append(f"    #{h['seq']:<5} {h['node']:<8} {h['field']}: {h['from']} -> {h['to']} "
                         f"({h['event']}{cause})")
    _print(args, w, "\n".join(lines))


def cmd_status(args, rx):
    st = rx.status()
    lines = [f"{label:<11} " + ", ".join(f"{k}={v}" for k, v in sorted(c.items()))
             for label, c in sorted(st["counts"].items())]
    if st["tasks_at_risk"]:
        lines.append(f"Tasks at risk: {', '.join(st['tasks_at_risk'])}")
    _print(args, st, "\n".join(lines) or "Empty store.")


def cmd_audit(args, rx):
    a = rx.audit()
    lines = [f"clean: {a['clean']}"]
    for k, v in a["counts"].items():
        if v:
            lines.append(f"  {k:<18} {v}")
    for b in a["beliefs"]:
        lines.append(f"  {b['id']:<8} [{b['status']}] {b['text']}")
    for d in a["superseded_live"]:
        deps = ", ".join(f"{n['label']} {n['id']}" for n in d["live_dependents"])
        lines.append(f"  SUPERSEDED {d['id']} still supports: {deps}")
    for t in a["broken_tasks"]:
        lines.append(f"  {t['id']:<8} [{t['status']}{' (at risk)' if t['at_risk'] else ''}] {t['text']}")
    for m in a["missing_sources"]:
        lines.append(f"  MISSING {m['ref']} ({m['id']})")
    _print(args, a, "\n".join(lines))


def cmd_next(args, rx):
    s = rx.next_step(args.agent, args.lease)
    text = "Nothing to do." if s["action"] == "idle" else f"{s['action']}: {s['id']} {s.get('text')}"
    _print(args, s, text)


def cmd_riskiest(args, rx):
    rows = rx.riskiest(args.n)
    _print(args, rows, "\n".join(f"{r['exposure']:>4}  {r['id']:<8} [{r['status']}] {r['text']}"
                                 for r in rows) or "No unchecked assumptions.")


def cmd_assume(args, rx):
    aid = rx.assume(args.text, args.supported_by, args.affects)
    _print(args, {"id": aid}, f"Assumption {aid}: {args.text}")


def cmd_affects(args, rx):
    res = rx.affects(args.id, args.files)
    _print(args, res, f"Files that depend on {args.id}: {', '.join(res['affects']) or 'none'}")


def cmd_guard(args, rx):
    """List the files that must not be edited yet, and why."""
    from .guard import blocks
    found = blocks(rx)
    lines = []
    for b in found:
        lines.append(f"{', '.join(b['files'])}  [{b['node']} {b['text']}]")
        lines += [f"    {c['do']} {c['id']}: {c['text']} {c['why']}" for c in b["causes"]]
    _print(args, {"blocks": found}, "\n".join(lines) or "No files are blocked.")


def cmd_decide(args, rx):
    did = rx.decide(args.text, args.rests_on, args.supersedes, args.rationale, args.alternatives, args.affects)
    _print(args, {"id": did}, f"Decision {did}: {args.text}")


def cmd_add_task(args, rx):
    tid = rx.add_task(args.text, args.implements, args.depends_on, args.affects)
    _print(args, {"id": tid}, f"Task {tid}: {args.text}")


def cmd_contradict(args, rx):
    res = rx.contradict(args.fact, args.assumption)
    _print(args, res, f"{args.assumption} contradicted by {args.fact}.\n"
                      f"  invalidated: {', '.join(res['invalidated']) or '-'}\n"
                      f"  reopened:    {', '.join(res['reopened']) or '-'}")


def cmd_claim(args, rx):
    res = rx.claim(args.agent, args.id, args.lease)
    _print(args, res, f"Claimed {args.id}" if res["claimed"] else f"Refused: {res['reason']}")


def cmd_complete(args, rx):
    res = rx.complete(args.agent, args.id, args.output)
    _print(args, res, f"{args.id} done. Outputs: {', '.join(res['outputs']) or '-'}")


def cmd_release(args, rx):
    res = rx.release(args.agent, args.id, args.note)
    _print(args, res, f"Released {args.id}" if res["released"] else f"{args.agent} held no claim on {args.id}")


def cmd_note(args, rx):
    res = rx.note(args.agent, args.id, args.text)
    _print(args, res, f"Note {res['id']} on {args.id}")


def cmd_notices(args, rx):
    rows = rx.notices(args.agent, mark_read=not args.peek)
    _print(args, rows, "\n".join(f"[{r['kind']}] {r['text']}" for r in rows) or "No unread notices.")


def cmd_retitle(args, rx):
    res = rx.retitle(args.id, args.text)
    _print(args, res, f"{args.id}: {args.text}")


def cmd_lesson(args, rx):
    sources = [rx.file(p) for p in args.from_] + [rx.url(u) for u in args.url] + \
        [rx.user(t) for t in args.user] + list(args.derived)
    fid = rx.lesson(args.tried, args.outcome, sources, args.agent, args.confidence)
    _print(args, {"id": fid}, f"Lesson {fid}: tried {args.tried}; {args.outcome}")


def cmd_ask(args, rx):
    qid = rx.ask(args.text, args.about, args.blocks, args.agent)
    _print(args, {"id": qid}, f"Question {qid}: {args.text}")


def cmd_answer(args, rx):
    sources = [rx.file(p) for p in args.from_] + [rx.url(u) for u in args.url] + [rx.user(t) for t in args.user]
    res = rx.answer(args.id, args.text, args.fact, sources, args.agent)
    _print(args, res, f"{args.id} answered by {res['answer']}. Unblocked: {', '.join(res['unblocked']) or '-'}")


def cmd_dismiss(args, rx):
    res = rx.dismiss_question(args.id, args.reason, args.agent)
    _print(args, res, f"{args.id} dropped. Unblocked: {', '.join(res['unblocked']) or '-'}")


def cmd_questions(args, rx):
    rows = rx.questions(None if args.all else "open")
    lines = [f"{q['id']:<6} [{q['status']}] {q['text']}" + (f"  blocks {', '.join(q['blocks'])}" if q["blocks"] else "")
             + (f"  answered by {q['answer']}" if q.get("answer") else "") for q in rows]
    _print(args, rows, "\n".join(lines) or "No open questions.")


def cmd_handoff(args, rx):
    hid = rx.handoff(args.agent, args.summary, args.about)
    _print(args, {"id": hid}, f"Handoff {hid} left by {args.agent}")


def cmd_handoffs(args, rx):
    rows = rx.handoffs(args.limit)
    lines = [f"{h['id']} by {h['by']}: {h['text']}" for h in rows]
    _print(args, rows, "\n".join(lines) or "No handoffs.")


def cmd_forget(args, rx):
    res = rx.forget(args.id)
    _print(args, res, f"{args.id} erased. Now stale: {', '.join(res['stale']) or '-'}; "
                      f"at risk: {', '.join(res['at_risk']) or '-'}")


def cmd_export(args, rx):
    data = rx.store.export()
    out = json.dumps(data, indent=2, default=str)
    if args.output:
        Path(args.output).write_text(out)
        print(f"Wrote {len(data['nodes'])} nodes and {len(data['edges'])} edges to {args.output}")
    else:
        print(out)


def cmd_view(args, rx):
    import webbrowser

    from .viewer import render

    out = Path(args.output or Path(args.store).with_suffix(".html"))
    out.write_text(render(rx.store.export(), source=Path(args.store).name))
    print(f"Wrote {out}")
    if not args.no_open:
        webbrowser.open(out.resolve().as_uri())


def cmd_demo(args):
    if args.solo:
        from .solo import run_solo

        res = run_solo(args.workdir, say=(lambda _: None) if args.quiet else print)
        ok = set(res["flagged"]) == set(res["contradicted"]) and res["untouched"] == "unverified"
        print("\nSolo demo:", "stale memory caught before answering" if ok else "UNEXPECTED RESULT")
        return 0 if ok else 1
    from .demo import main as demo_main

    return demo_main(args)


def cmd_bench(args):
    from .bench import run

    return run(args.graphs, write=not args.no_write)


def cmd_serve_mcp(args):
    from .mcp_server import main as serve_main

    return serve_main(args)


# ---------------------------------------------------------------------- parser
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="plumbline", description="Agent memory that knows when it is stale.")
    p.add_argument("--store", default=os.environ.get("PLUMBLINE_STORE", "plumbline.rl"),
                   help="store file (default: $PLUMBLINE_STORE or ./plumbline.rl)")
    p.add_argument("--root", default=os.environ.get("PLUMBLINE_ROOT"),
                   help="directory relative file sources resolve against (default: the root saved in the "
                        "store, else the current directory for a new store)")
    p.add_argument("--json", action="store_true", help="print JSON")
    p.add_argument("--read-only", action="store_true", help="open the store without writing (inspection only)")
    sub = p.add_subparsers(dest="command", required=True)

    def add(name, fn, help_):
        sp = sub.add_parser(name, help=help_)
        sp.set_defaults(fn=fn)
        return sp

    def affects(sp):
        sp.add_argument("--affects", action="append", metavar="PATH",
                        help="a file or pattern that depends on it (repeatable); edits wait while it is weak")

    add("init", cmd_init, "create the store")
    sp = add("remember", cmd_remember, "store a fact with its sources")
    sp.add_argument("text")
    sp.add_argument("--from", dest="from_", action="append", default=[], metavar="PATH")
    sp.add_argument("--url", action="append", default=[])
    sp.add_argument("--user", action="append", default=[], metavar="STATEMENT")
    sp.add_argument("--derived", action="append", default=[], metavar="FACT_ID")
    sp.add_argument("--agent")
    sp.add_argument("--confidence", type=float, help="how sure you are, 0 to 1")
    sp.add_argument("--origin", help="where the files or URLs got it from: a DOI, URL or name")
    sp.add_argument("--quote", help="the exact words the fact rests on; edits elsewhere do not make it stale")
    sp.add_argument("--symbol", help="or the Python function, class or constant, e.g. Session.refresh")
    sp = add("recall", cmd_recall, "search memories")
    sp.add_argument("query")
    sp.add_argument("--limit", type=int, default=5)
    sp.add_argument("--kind", action="append", choices=["Fact", "Assumption", "Decision", "Task", "Note", "Question", "Handoff", "Lesson"],
                    help="limit to these kinds (repeatable; default: Fact, Assumption, Decision)")
    sp = add("check", cmd_check, "re-hash sources and flag stale memory")
    sp.add_argument("--fail-on-stale", action="store_true", help="exit 1 if anything is stale")
    sp = add("verify", cmd_verify, "record the result of a re-check")
    sp.add_argument("id")
    g = sp.add_mutually_exclusive_group(required=True)
    g.add_argument("--true", dest="still_true", action="store_true")
    g.add_argument("--false", dest="still_true", action="store_false")
    sp.add_argument("--note", default="")
    sp.add_argument("--agent", help="who re-checked it")
    sp.add_argument("--confidence", type=float, help="how sure you are, 0 to 1")
    sp = add("why", cmd_why, "show what a node rests on and its history")
    sp.add_argument("id")
    sp.add_argument("--history", type=int, default=20)
    add("status", cmd_status, "counts by status")
    add("audit", cmd_audit, "report stale, contradicted, superseded and broken work")
    sp = add("next", cmd_next, "claim the next step for an agent")
    sp.add_argument("--agent", required=True)
    sp.add_argument("--lease", type=float, default=300)
    sp = add("riskiest", cmd_riskiest, "unchecked assumptions by exposure")
    sp.add_argument("-n", type=int, default=5)
    sp = add("assume", cmd_assume, "record an assumption")
    sp.add_argument("text")
    sp.add_argument("--supported-by", nargs="*", default=[])
    affects(sp)
    sp = add("affects", cmd_affects, "say which files depend on a belief, decision or task")
    sp.add_argument("id")
    sp.add_argument("files", nargs="*", help="paths or patterns relative to the project root; none clears the list")
    add("guard", cmd_guard, "list files that must not be edited until something is checked")
    sp = add("decide", cmd_decide, "record a decision")
    sp.add_argument("text")
    sp.add_argument("--rests-on", nargs="+", required=True)
    sp.add_argument("--supersedes")
    sp.add_argument("--rationale", help="why this decision")
    sp.add_argument("--alternative", action="append", default=[], dest="alternatives",
                    help="something considered and rejected, with the reason (repeatable)")
    affects(sp)
    sp = add("add-task", cmd_add_task, "add a task implementing a decision")
    sp.add_argument("text")
    sp.add_argument("--implements", required=True)
    sp.add_argument("--depends-on", nargs="*", default=[])
    affects(sp)
    sp = add("contradict", cmd_contradict, "a fact contradicts an assumption")
    sp.add_argument("fact")
    sp.add_argument("assumption")
    sp = add("claim", cmd_claim, "claim a task or a re-check")
    sp.add_argument("id")
    sp.add_argument("--agent", required=True)
    sp.add_argument("--lease", type=float, default=300)
    sp = add("complete", cmd_complete, "finish a claimed task")
    sp.add_argument("id")
    sp.add_argument("--agent", required=True)
    sp.add_argument("--output", action="append", default=[])
    sp = add("release", cmd_release, "give up a claim, optionally leaving a note")
    sp.add_argument("id")
    sp.add_argument("--agent", required=True)
    sp.add_argument("--note", default="")
    sp = add("note", cmd_note, "leave a note on a node for other agents")
    sp.add_argument("id")
    sp.add_argument("text")
    sp.add_argument("--agent", required=True)
    sp = add("notices", cmd_notices, "show (and mark read) an agent's unread notices")
    sp.add_argument("--agent", required=True)
    sp.add_argument("--peek", action="store_true", help="do not mark them read")
    sp = add("lesson", cmd_lesson, "record a dead end: what was tried and why it failed")
    sp.add_argument("tried")
    sp.add_argument("outcome")
    sp.add_argument("--from", dest="from_", action="append", default=[], metavar="PATH")
    sp.add_argument("--url", action="append", default=[])
    sp.add_argument("--user", action="append", default=[], metavar="STATEMENT")
    sp.add_argument("--derived", action="append", default=[], metavar="FACT_ID")
    sp.add_argument("--agent")
    sp.add_argument("--confidence", type=float)
    sp = add("ask", cmd_ask, "record an open question")
    sp.add_argument("text")
    sp.add_argument("--about", nargs="*", default=[])
    sp.add_argument("--blocks", nargs="*", default=[], metavar="TASK_ID")
    sp.add_argument("--agent")
    sp = add("answer", cmd_answer, "answer a question with a new or an existing fact")
    sp.add_argument("id")
    sp.add_argument("text", nargs="?")
    sp.add_argument("--fact", metavar="FACT_ID")
    sp.add_argument("--from", dest="from_", action="append", default=[], metavar="PATH")
    sp.add_argument("--url", action="append", default=[])
    sp.add_argument("--user", action="append", default=[], metavar="STATEMENT")
    sp.add_argument("--agent")
    sp = add("dismiss", cmd_dismiss, "close a question that no longer matters")
    sp.add_argument("id")
    sp.add_argument("--reason", default="")
    sp.add_argument("--agent")
    sp = add("questions", cmd_questions, "list open questions")
    sp.add_argument("--all", action="store_true", help="include answered and dropped ones")
    sp = add("handoff", cmd_handoff, "leave a summary for the next agent")
    sp.add_argument("summary")
    sp.add_argument("--agent", required=True)
    sp.add_argument("--about", nargs="*", default=[])
    sp = add("handoffs", cmd_handoffs, "show the latest handoffs")
    sp.add_argument("--limit", type=int, default=3)
    sp = add("forget", cmd_forget, "erase a fact, note, question or handoff for good (what rested on a fact goes stale)")
    sp.add_argument("id")
    sp = add("retitle", cmd_retitle, "re-word a task, decision, assumption or fact (logged)")
    sp.add_argument("id")
    sp.add_argument("text")
    sp = add("export", cmd_export, "dump the graph as JSON")
    sp.add_argument("-o", "--output")

    sp = add("view", cmd_view, "write a self-contained HTML view of the graph and open it")
    sp.add_argument("-o", "--output", help="HTML file (default: <store>.html)")
    sp.add_argument("--no-open", action="store_true", help="do not open a browser")

    sp = sub.add_parser("demo", help="run a scenario: license change (default), --research, or --software")
    sp.set_defaults(fn=cmd_demo, standalone=True)
    sp.add_argument("--scenario", default=None, help="scenario.yaml (default: demo/scenario.yaml)")
    sp.add_argument("--research", action="store_true",
                    help="the corrected-evidence battery-research scenario (demo/research/scenario.yaml)")
    sp.add_argument("--software", action="store_true",
                    help="the framework-upgrade software scenario (demo/software/scenario.yaml)")
    sp.add_argument("--workdir", default=None, help="where to copy the docs and create the store")
    sp.add_argument("--agents", choices=["scripted", "rule", "mock", "llm"], default="scripted",
                    help="scripted: no model; rule: offline rule-based model through the agent harness; "
                         "mock: like rule, but narrated and paced for a live demo; "
                         "llm: live Claude agents (needs an API key)")
    sp.add_argument("--pace", type=float, default=1.0,
                    help="mock only: scale the simulated thinking time (0 = as fast as possible)")
    sp.add_argument("--serve", type=int, metavar="PORT",
                    help="serve the live graph viewer at http://127.0.0.1:PORT/viewer during the run")
    sp.add_argument("--no-wait", action="store_true", help="with --serve: stop the viewer when the run ends")
    sp.add_argument("--trace", action="store_true",
                    help="print every agent action as it happens (default for mock and llm)")
    sp.add_argument("--record", action="store_true", help="record model calls to demo/recordings/")
    sp.add_argument("--replay", action="store_true", help="replay the recorded agent run (no API key)")
    sp.add_argument("--recording", default=None, help="recording file (default: demo/recordings/<scenario>.jsonl)")
    sp.add_argument("--quiet", action="store_true")
    sp.add_argument("--solo", action="store_true", help="run the solo coding-agent demo instead")

    sp = sub.add_parser("bench", help="run the benchmark and write bench/results.md")
    sp.set_defaults(fn=cmd_bench, standalone=True)
    sp.add_argument("--graphs", type=int, default=50, help="number of synthetic graphs")
    sp.add_argument("--no-write", action="store_true", help="print only, do not write bench/results.md")

    sp = sub.add_parser("serve-mcp", help="start the MCP server (owns the store)")
    sp.set_defaults(fn=cmd_serve_mcp, standalone=True)
    sp.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    sp.add_argument("--port", type=int, default=8765)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if getattr(args, "standalone", False):
        return args.fn(args) or 0
    from . import PlumblineError, guard

    try:
        rx = _open(args)
    except Exception as e:  # relate.exceptions.OperationalError
        if "storage locked" in str(e):
            print(f"plumbline: {args.store} is held by another process "
                  "(is `plumbline serve-mcp` running? use its MCP tools instead)", file=sys.stderr)
            return EXIT_LOCKED
        raise
    try:
        code = args.fn(args, rx) or 0
        guard.refresh(rx)
        return code
    except PlumblineError as e:
        print(f"plumbline: {e}", file=sys.stderr)
        return 2
    finally:
        rx.close()


if __name__ == "__main__":
    sys.exit(main())
