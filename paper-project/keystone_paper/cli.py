"""keystone-paper: read a draft, score it, and see what to check again after a change."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__, cited, report
from .checks import recheck, score
from . import review as reviewing
from .collect import dois, fetch, read_all, size
from .combine import carry_over, combine, resolve, source_names
from .extract import chunks, read_cited_paper, read_paper
from .llm import CHUNK, Model, ModelError, choose
from .lookup import HOSTS, TEXT_HOSTS, PublicWeb, Web
from .paper import GraphError, build, load, save
from .read import Draft, DraftError, read_draft
from .text import find_doi, short


def say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def write(paper: dict, draft: Draft | None, out: Path) -> dict:
    result = score(paper, draft)
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.md").write_text(report.markdown(paper, result), "utf-8")
    (out / "report.html").write_text(report.html(paper, result), "utf-8")
    return result


def summary(paper: dict, result: dict, out: Path) -> None:
    print(f"\n{len(result['claims'])} claims, {len(result['findings'])} things to look at:")
    for f in result["findings"]:
        print(f"  {f['title']}" + (f"  [{', '.join(x.removeprefix('paper:') for x in f['ids'][:4])}]" if f["ids"] else ""))
    if result.get("undecided"):
        print(f"\n{result['undecided']} possible matches wait for your decision in the report.")
    if any("NOT " in n for n in paper["notes"]):
        print("\nPart of the draft was not read. See the top of the report.")
    print(f"\nOpen {out / 'report.html'} (or report.md). The graph is {out / 'paper-graph.json'}.")


def run(draft_path: Path, model: Model, size: int, out: Path, folder: Path | None, retractions: bool,
        web: Web | None = None, doi: str = "",
        record: dict | None = None, brief: bool = False) -> dict:
    """``web`` is given when citations are to be looked up."""
    graph = out / "paper-graph.json"
    draft = read_draft(draft_path)
    if not brief:
        say(f"The text goes to: {model.goes_to}")
    if web and not brief:
        say(f"The reference list goes to: {HOSTS}")
    elif retractions and not brief:
        say("DOIs of the references go to: api.crossref.org")
    paper = read_paper(draft, model, size, say)
    paper["doi"] = doi or draft.doi
    paper.update({k: v for k, v in (record or {}).items() if v})
    texts: dict[str, Draft] = {}
    if folder:
        pairs, problems = cited.match(folder, paper["papers"], say)
        paper["notes"] += [f"Cited paper not used: {p}" for p in problems]
        for item, text in pairs:
            texts[item["id"]] = text
            say(f"Reading cited paper {text.name}")
            try:
                read_cited_paper(paper, item, text, model, size, say)
            except ModelError as e:
                paper["notes"].append(f"Cited paper not used: {text.name}: {e}")
    if web:
        cited.check_citations(paper, draft, texts, model, size, web, say)
    elif retractions:
        say("Asking Crossref about retractions")
        cited.check_retractions(paper, say=say)
    out.mkdir(parents=True, exist_ok=True)
    result = write(paper, draft, out)
    save(paper, graph)
    if not brief:
        summary(paper, result, out)
    return paper


def cmd_references(a: argparse.Namespace) -> int:
    draft, web = read_draft(a.draft), PublicWeb()
    if not draft.refs:
        raise DraftError(f"{a.draft.name}: no reference list was recognised")
    say(f"The reference list goes to: {HOSTS}. No model is used.")
    titles = {"ok": "fits", "details": "DETAILS DIFFER", "doi-wrong": "DOI BELONGS TO ANOTHER PAPER", "doi-missing": "DOI DOES NOT EXIST",
              "not-found": "NOT FOUND", "elsewhere": "DOI exists, registered outside Crossref, details not compared", "unchecked": "could not check"}
    bad = 0
    for ref in draft.refs.values():
        item = {"id": "paper:" + ref.id, "text": ref.text, "doi": ref.doi}
        work = cited.check_reference(item, web)
        if work:
            cited.note_updates(item, work)
        r = item["reference"]
        bad += r["status"] in ("details", "doi-wrong", "doi-missing", "not-found") or bool(item.get("retracted"))
        print(f"{ref.id}: {titles[r['status']]}{', RETRACTED' if item.get('retracted') else ''}. {short(ref.text)}")
        for line in r["problems"] + (["registered: " + r["registered"]] if r.get("registered") and r["status"] != "ok" else []):
            print(f"    {line}")
    print(f"\n{len(draft.refs)} references, {bad} to look at.")
    return 0


def cmd_read(a: argparse.Namespace) -> int:
    out = a.out or a.draft.with_name(a.draft.stem + "-evidence")
    if (out / "paper-graph.json").exists() and not a.force:
        say(f"{out / 'paper-graph.json'} exists and may hold your corrections. Use another --out, or --force to replace it.")
        return 2
    if a.cited and not a.cited.is_dir():
        raise DraftError(f"no such folder: {a.cited}")
    run(a.draft, choose(a.llm, a.model, a.base_url), a.chunk or CHUNK[a.llm], out, a.cited, a.check_retractions,
        PublicWeb() if a.check_citations else None, doi=find_doi(a.doi))
    return 0


def cmd_outline(a: argparse.Namespace) -> int:
    d = read_draft(a.draft)
    last = None
    for p in d.passages:
        if (p.section, p.role) != last:
            last = (p.section, p.role)
            same = [q for q in d.passages if (q.section, q.role) == last]
            print(f"{p.section or '(no heading)'}  [{p.role}]  {len(same)} passages, {sum(len(q.text) for q in same)} characters")
    marks = [c for p in d.passages for c in d.cites(p)]
    print(f"\nFigures and tables: {', '.join(d.labels) or 'none'}")
    print(f"References: {len(d.refs)}. Citation marks: {len(marks)}, of which {sum(bool(c.missing) for c in marks)} point to no reference.")
    print(f"Parts sent to the model: {len(chunks(d.passages, a.chunk))} of up to {a.chunk} characters")
    for n in d.notes:
        print("Note: " + n)
    return 0


def cmd_score(a: argparse.Namespace) -> int:
    paper = load(a.graph)
    if a.draft and paper.get("sources"):
        raise GraphError("--draft fits the graph of a single paper, not a combined one")
    draft = read_draft(a.draft) if a.draft else None
    out = a.out or a.graph.parent
    if a.db:
        if a.db.exists():
            raise GraphError(f"{a.db} exists already")
        build(resolve(paper), str(a.db)).close()
    result = write(paper, draft, out)
    if out / "paper-graph.json" != a.graph:
        save(paper, out / "paper-graph.json")
    if not draft and not paper.get("sources"):
        say("Without --draft, the numbers in the abstract are not checked.")
    summary(paper, result, out)
    return 0


def cmd_collect(a: argparse.Namespace) -> int:
    wanted, chunk = dois(a.dois), a.chunk or CHUNK[a.llm or "openai"]
    model = choose(a.llm, a.model, a.base_url) if a.llm else None
    web = PublicWeb()
    say(f"The {len(wanted)} DOIs go to: {TEXT_HOSTS}")
    if a.check_citations:
        say(f"The reference lists go to: {HOSTS}")
    papers, missing = fetch(wanted, a.out, web, say)
    total = [0, 0]
    for doi, (_, draft, record) in papers.items():
        characters, cites, parts = size(draft, chunk)
        total = [total[0] + characters, total[1] + parts]
        print(f"{doi}: {short(draft.title)}\n    {characters} characters, {len(draft.refs)} references, {cites} citations, {parts} parts"
              + (f", {record['license']}" if record.get("license") else "") + (", RETRACTED" if record.get("retracted") else ""))
    for doi, why in missing.items():
        print(f"{doi}: NOT USED, {why}")
    print(f"\n{len(papers)} of {len(wanted)} papers, about {total[0] // 4000} thousand tokens of text in {total[1]} parts.")
    if not model:
        print("Add --llm to read them.")
        return 0 if papers else 1
    say(f"The papers go to: {model.goes_to}")
    done, failed = read_all(papers, lambda doi, path, record: run(path, model, chunk, path.parent, None, False, web if a.check_citations else None,
                                                                   doi, record, brief=True), say)
    for doi, why in failed.items():
        print(f"{doi}: not read, {why}")
    print(f"\n{len(done)} of {len(papers)} papers have a graph in {a.out}.")
    if len(done) < 2:
        return 0 if done else 1
    a.graphs, a.out, a.update = done, a.out / "together", True
    return cmd_combine(a)


def cmd_combine(a: argparse.Namespace) -> int:
    graph = a.out / "paper-graph.json"
    if graph.exists() and not a.update:
        say(f"{graph} exists. Use another --out, or --update to build it again. --update keeps your decisions on matches, "
            "but other corrections belong in the graphs of the single papers.")
        return 2
    paths = [p / "paper-graph.json" if p.is_dir() else p for p in a.graphs]
    if len({p.resolve() for p in paths}) < 2:
        raise GraphError("give at least two graphs")
    if graph.resolve() in [p.resolve() for p in paths]:
        raise GraphError("--out is the folder of one of the graphs")
    old = load(graph) if graph.exists() else None
    model = choose(a.llm, a.model, a.base_url) if a.llm else None
    if model:
        say(f"The claims go to: {model.goes_to}")
    paper = combine([load(p) for p in paths], model, say)
    if old and old.get("sources"):
        kept, lost = carry_over(old, paper)
        say(f"Decisions kept: {kept}" + (f", no longer fitting: {lost}" if lost else ""))
    result = write(paper, None, a.out)
    save(paper, graph)
    for k, v in source_names(paper).items():
        print(f"{k}: {v}")
    summary(paper, result, a.out)
    return 0


def cmd_review(a: argparse.Namespace) -> int:
    graph = a.graph / "paper-graph.json" if a.graph.is_dir() else a.graph
    paper = load(graph)
    if a.check:
        try:
            old = reviewing.validate(json.loads(a.check.read_text("utf-8")))
        except ValueError as e:
            raise GraphError(f"{a.check}: {e}") from e
        found = reviewing.changes(paper, old)
        for x in found:
            print(f"- {x['section'] + ': ' if x['section'] else ''}{x['text']}\n    {x['why']}")
        print(f"\n{len(found)} things to look at again." if found else "Nothing in the review needs another look.")
        return 0
    out = a.out or graph.parent / "review"
    if (out / "review.md").exists() and not a.force:
        say(f"{out / 'review.md'} exists and may hold your text. Use another --out, --force to replace it, or --check {out / 'review.json'} "
            "to see what changed.")
        return 2
    model = choose(a.llm, a.model, a.base_url) if a.llm else None
    if model:
        say(f"The claims go to: {model.goes_to}")
    checker = None
    if a.check_model or a.check_llm or a.check_base_url:
        if not model:
            raise ModelError("a model for the second check needs one that writes: add --llm")
        # A server given for writing is used for checking too, unless the check names another kind or address.
        checker = choose(a.check_llm or a.llm, a.check_model or (a.model if not a.check_llm else None),
                         a.check_base_url or (a.base_url if not a.check_llm else None))
        say(f"The second check goes to: {checker.goes_to}")
    made = reviewing.draft(paper, a.title, model, a.chunk or CHUNK[a.llm or "openai"], say, checker)
    out.mkdir(parents=True, exist_ok=True)
    (out / "review.md").write_text(reviewing.markdown(paper, made), "utf-8")
    (out / "review.json").write_text(json.dumps(made, indent=2, ensure_ascii=False) + "\n", "utf-8")
    written = sum(len(s["sentences"]) for s in made["sections"])
    print(f"{len(made['sections'])} sections" + (f", {written} sentences, {len(made['left_out'])} left out after the checks" if model else
                                                   ", without text. Add --llm to have them written") + f".\nOpen {out / 'review.md'}.")
    return 0


def cmd_recheck(a: argparse.Namespace) -> int:
    paper = load(a.graph)
    try:
        r = recheck(paper, a.changed)
    except KeyError as e:
        names = sorted({f for x in paper["results"] for f in x.get("shown_in", [])}) + [d["name"] for d in paper["datasets"]]
        raise GraphError(f"{e.args[0]!r} is not in the graph. Known figures, tables and data: {', '.join(names) or 'none'}") from e
    if not r["sentences"]:
        print("No claim or result in the graph rests on it.")
    for x in r["sentences"]:
        print(f"{x['id']:>4}  {x['section']}: {x['quote']}")
    return 0


def cmd_demo(a: argparse.Namespace) -> int:
    from .demo import Prepared, PreparedWeb, decide, folder
    say("Example with an invented paper and prepared answers. No model is used and nothing is sent, "
        "also where the steps below name an address.")
    out = a.out or Path("paper-demo")
    paper = run(folder() / "draft.md", Prepared(), 40_000, out, folder() / "cited", False, PreparedWeb())
    print("\nIf Table 2 is redone, these sentences need another look:")
    for x in recheck(paper, ["Table 2"])["sentences"]:
        print(f"{x['id']:>4}  {x['section']}: {x['quote']}")
    print("\nJoined with the graphs of two other invented papers:")
    both = out / "combined"
    main(["combine", str(out), *map(str, sorted((folder() / "graphs").iterdir())), "--out", str(both), "--update"])
    print("\nA review drafted from them, after deciding on three of the matches:")
    joined = load(both / "paper-graph.json")
    decide(joined)
    made = reviewing.draft(joined, "Deep roots and barley under drought (invented example)", Prepared(), say=say)
    (both / "review.md").write_text(reviewing.markdown(joined, made), "utf-8")
    print(f"Open {both / 'review.md'}.")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="keystone-paper", description="See what each claim in a paper draft really rests on.")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="command", required=True)
    s = sub.add_parser("read", help="read a draft with your own model and write the graph and the report")
    s.add_argument("draft", type=Path, help="Word, LaTeX, Markdown or plain text file")
    s.add_argument("--llm", required=True, choices=list(CHUNK), help="ollama: local. openai: any compatible server. "
                   "anthropic: the API. claude: your own Claude Code")
    s.add_argument("--model", help="model name as the server knows it")
    s.add_argument("--base-url", help="address of the server, such as http://gpu01:8000/v1")
    s.add_argument("--cited", type=Path, metavar="FOLDER", help="files of cited papers, to find out which data they rest on")
    s.add_argument("--check-retractions", action="store_true", help="send the DOIs of the references to api.crossref.org")
    s.add_argument("--check-citations", action="store_true", help="look up every cited reference, and compare your claims with "
                   "the free text or abstract of the papers they cite. Sends the reference list to public registries")
    s.add_argument("--doi", default="", help="DOI of this paper, if it has one, so that graphs of other papers can be joined to it")
    s.add_argument("--chunk", type=int, help="characters per request; lower it for a small context window")
    s.add_argument("--out", type=Path, help="output folder (default: next to the draft)")
    s.add_argument("--force", action="store_true", help="replace an existing graph")
    s.set_defaults(fn=cmd_read)
    s = sub.add_parser("outline", help="show what is read from a draft, without a model")
    s.add_argument("draft", type=Path)
    s.add_argument("--chunk", type=int, default=24_000)
    s.set_defaults(fn=cmd_outline)
    s = sub.add_parser("references", help="check the reference list against Crossref, without a model")
    s.add_argument("draft", type=Path)
    s.set_defaults(fn=cmd_references)
    s = sub.add_parser("score", help="score a graph again after corrections, without a model")
    s.add_argument("graph", type=Path)
    s.add_argument("--draft", type=Path, help="also check numbers, and sentences that are gone from the draft")
    s.add_argument("--out", type=Path)
    s.add_argument("--db", type=Path, help="also save the graph as a Relate database at this new path")
    s.set_defaults(fn=cmd_score)
    s = sub.add_parser("collect", help="fetch open-access papers by DOI, build a graph of each, and join them")
    s.add_argument("dois", nargs="+", help="DOIs, or files that hold them")
    s.add_argument("--out", type=Path, required=True)
    s.add_argument("--llm", choices=list(CHUNK), help="without it, the papers are only fetched and listed")
    s.add_argument("--model")
    s.add_argument("--base-url")
    s.add_argument("--chunk", type=int)
    s.add_argument("--check-citations", action="store_true", help="also check the references of every paper; this takes much longer")
    s.set_defaults(fn=cmd_collect)
    s = sub.add_parser("combine", help="join the graphs of several papers and see what they rest on together")
    s.add_argument("graphs", nargs="+", type=Path, help="paper-graph.json files, or the folders they are in")
    s.add_argument("--out", type=Path, required=True)
    s.add_argument("--update", action="store_true", help="build an existing combined graph again and keep your decisions")
    s.add_argument("--llm", choices=list(CHUNK), help="let a model propose which claims say the same or the opposite")
    s.add_argument("--model")
    s.add_argument("--base-url")
    s.set_defaults(fn=cmd_combine)
    s = sub.add_parser("review", help="draft a review from a joined graph")
    s.add_argument("graph", type=Path, help="the joined paper-graph.json, or its folder")
    s.add_argument("--title", default="")
    s.add_argument("--out", type=Path, help="output folder (default: review/ next to the graph)")
    s.add_argument("--llm", choices=list(CHUNK), help="without it you get the tables, disagreements and gaps, but no text")
    s.add_argument("--model")
    s.add_argument("--base-url")
    s.add_argument("--chunk", type=int)
    s.add_argument("--check-model", help="another model for the second check, so that no model checks its own text")
    s.add_argument("--check-llm", choices=list(CHUNK), help="when the checking model is reached in another way than the writing one")
    s.add_argument("--check-base-url")
    s.add_argument("--force", action="store_true", help="replace an existing draft")
    s.add_argument("--check", type=Path, metavar="REVIEW.JSON", help="list what to look at again in an earlier review, without a model")
    s.set_defaults(fn=cmd_review)
    s = sub.add_parser("recheck", help="list the sentences that rest on a figure, table, dataset, result or cited paper")
    s.add_argument("graph", type=Path)
    s.add_argument("changed", nargs="+", help='for example "Figure 3"')
    s.set_defaults(fn=cmd_recheck)
    s = sub.add_parser("demo", help="run an invented example without a model")
    s.add_argument("--out", type=Path)
    s.set_defaults(fn=cmd_demo)
    a = p.parse_args(argv)
    if getattr(a, "doi", "") and not find_doi(a.doi):
        p.error(f"not a DOI: {a.doi}")
    if getattr(a, "chunk", None) is not None and a.chunk < 1000:
        p.error("--chunk must be at least 1000")
    try:
        return a.fn(a)
    except (DraftError, GraphError, ModelError, OSError) as e:
        say(f"keystone-paper: {e}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
