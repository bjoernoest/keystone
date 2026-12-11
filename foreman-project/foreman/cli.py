"""Foreman CLI."""
from __future__ import annotations

import argparse
import json
import sys

from .engine import PlanGovernor, Policy
from .fixtures import payment_migration
from .graph import PlanGraph


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="foreman", description="Graph-native plan governance.")
    p.add_argument("--store", default="foreman.rl")
    p.add_argument("--json", action="store_true")
    sub = p.add_subparsers(dest="command", required=True)
    sp = sub.add_parser("demo", help="run the deterministic gate-vs-no-gate demo")
    sp.set_defaults(fn=lambda a: cmd_demo(a))
    sp = sub.add_parser("status", help="show actions, assumptions and the current decision")
    sp.set_defaults(fn=lambda a: cmd_status(a))
    sp = sub.add_parser("decide", help="print the current routing decision")
    sp.set_defaults(fn=lambda a: cmd_decide(a))
    sp = sub.add_parser("verify", help="record a check result")
    sp.add_argument("check")
    sp.add_argument("--pass", dest="passed", action="store_true")
    sp.add_argument("--fail", dest="passed", action="store_false")
    sp.set_defaults(passed=True)
    sp.add_argument("--note", default="")
    sp.set_defaults(fn=lambda a: cmd_verify(a))
    sp = sub.add_parser("complete", help="mark an action done")
    sp.add_argument("action")
    sp.add_argument("--note", default="")
    sp.set_defaults(fn=lambda a: cmd_complete(a))
    args = p.parse_args(argv)
    return args.fn(args) or 0


def _print(data, text, as_json):
    print(json.dumps(data, indent=2, default=str) if as_json else text)


def cmd_demo(args):
    from .demo import run
    if args.json:
        print(json.dumps(run(say=lambda _: None), indent=2, default=str))
    else:
        run()
    return 0


def _gov(args):
    return PlanGovernor(PlanGraph(args.store), Policy())


def cmd_status(args):
    gov = _gov(args)
    try:
        d = gov.decide()
        data = {"decision": d.as_dict(),
                "actions": [gov.g.get(a["id"]) | {"state": gov.action_state(a["id"])}
                            for a in gov._all_actions()],
                "assumptions": [{**gov.g.get(a), "state": gov.assumption_status(a)}
                                for a in gov._all_assumptions()]}
        lines = [f"{d.route}: {d.reason}"]
        for a in data["actions"]:
            lines.append(f"  {a['id']:<16} {a['state']:<18} {a['text']}")
        for a in data["assumptions"]:
            lines.append(f"  {a['id']:<16} {a['state']:<18} {a['text']}")
        _print(data, "\n".join(lines), args.json)
    finally:
        gov.g.close()
    return 0


def cmd_decide(args):
    gov = _gov(args)
    try:
        d = gov.decide()
        _print(d.as_dict(), f"{d.route}: {d.reason}", args.json)
    finally:
        gov.g.close()
    return 0


def cmd_verify(args):
    gov = _gov(args)
    try:
        res = gov.record_check(args.check, args.passed, args.note)
        _print(res, f"{args.check}: {'pass' if args.passed else 'fail'}", args.json)
    finally:
        gov.g.close()
    return 0


def cmd_complete(args):
    gov = _gov(args)
    try:
        res = gov.complete_action(args.action, args.note)
        _print(res, f"{args.action}: {res.get('status')}", args.json)
    finally:
        gov.g.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
