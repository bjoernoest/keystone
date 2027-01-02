# To do

Open points for Keystone, as of 2 January 2027. The order is the suggested order.

## 1. Bring the finished work to `main`

- [ ] Merge the merge request that holds this file, with a normal merge commit. It contains #11 to #15, which then close by themselves.
- [ ] Merge #10 (pixel art in the README). The code does not depend on it.
- [ ] Decide on #6 (header figure). Two divider lines in its box "What Keystone reports" slope slightly.
- [ ] Delete the branches that are merged.

## 2. Try it with a real model

Nothing below has run with a real model yet. All examples and tests use prepared answers. Do this before adding features.

- [ ] Paper tool: run `keystone-paper collect` on three open-access papers on one topic you know well. Note missed claims and wrong links.
- [ ] Map one paper by hand and compare: how many claims does each model find, and how many links are right?
- [ ] Citation check: judge about 30 verdicts by hand before trusting them.
- [ ] Review: count how many bad sentences pass the second check, with the same model and with another one (`--check-model`).
- [ ] Improve the instructions in `extract.py`, `compare.py`, `combine.py` and `review.py` from what you find.
- [ ] Agent benchmark in `bench/`: run it with a real model. So far only scripted agents were used.
- [ ] Try the edit gate and the hooks in a live Claude Code session.

## 3. Paper tool: known gaps

- [ ] Claims in very different words are not suggested as a match. Find candidates by meaning, not only by shared words.
- [ ] Datasets without an accession number are only matched by name.
- [ ] References: journal, volume and pages are not compared.
- [ ] Only claims are compared with the cited papers, not every sentence with a citation.
- [ ] Footnotes, equations and text in images are not read.
- [ ] Retractions of the papers in a set come from Europe PMC only. Ask Crossref too.

## 4. Paper tool: ideas

- [ ] Normalise the entities in claims: gene, trait, species, condition. The next two points need it.
- [ ] A claims graph for a lab: results nobody has used, and claims the lab builds on that rest on one experiment.
- [ ] Suggest missing links (A affects B, B affects C, nobody looked at A and C). Mark them as hypotheses, record how many were tried,
      and name the test that could prove each wrong.
- [ ] Link results to their data and code, so that a number can be computed again.
- [ ] Reviews: study quality and effect sizes.
- [ ] Publish graphs next to papers: agree on a stable format, and check the rights to the quotes.

## 5. Keystone, Plumbline and Foreman

- [ ] The three packages carry the same store code. Move it to a shared core.
- [ ] `ingest-ontologies`: read a graph from Open Ontologies (Turtle). An idea, not decided.
- [ ] `SUBMISSION.md` still has a placeholder for the video link. Add the link or remove the line.
