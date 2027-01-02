# To do

Open points for Keystone, as of 2 January 2027, in the suggested order. All code is merged to `main` (#1 to #16).

## 1. Update this folder

- [ ] Get the code, install it and try the demo. It needs Python 3.11 or newer, and no model.

  ```bash
  cd ~/Documents/scientific_intelligence/keystone
  git pull
  pip install -e keystone-project -e paper-project
  keystone-paper demo
  ```

  Open `paper-demo/report.html`. The joined papers and the review are in `paper-demo/combined/`.
- [ ] Delete the merged branches on GitHub: all except `main`.

## 2. Try the paper tool with a real model

It has not run with a real model yet. All examples and tests use prepared answers. Do this before adding features.

- [ ] Choose a topic you know well and three open-access papers on it, ideally ones that cite each other or share a dataset.
      Put their DOIs in `dois.txt`. (Claude can search for 10 to 20 papers when you name a topic.)
- [ ] See what is available, then read the papers:

  ```bash
  keystone-paper collect dois.txt --out first-test/
  export KEYSTONE_PAPER_KEY=<your LiteLLM key>
  keystone-paper collect dois.txt --out first-test/ --llm openai --base-url http://<your-litellm>/v1 --model <name>
  ```

- [ ] In each report, note missed claims and wrong links. With `first-test/` in this folder, Claude can read the graphs and improve the
      instructions in `extract.py`, `compare.py`, `combine.py` and `review.py`.
- [ ] Map one paper by hand and compare: how many claims does each model find, and how many links are right?
- [ ] Check the reference list of one of your own papers. This needs no model: `keystone-paper references draft.docx`
- [ ] Judge about 30 citation verdicts by hand (`read ... --check-citations`) before trusting them.
- [ ] Decide on the possible matches in `first-test/together/report.html`, then draft a review. Count the bad sentences that pass the second
      check, with the same model and with another one (`--check-model`).
- [ ] When three papers look right, go to 20 to 50.

## 3. Try Keystone's agent parts for real

- [ ] Agent benchmark in `bench/gate`: run it with a real model. So far only scripted agents were used.
- [ ] Try the edit gate and the hooks in a live Claude Code session.

## 4. Paper tool: known gaps

- [ ] Claims in very different words are not suggested as a match. Find candidates by meaning, not only by shared words.
- [ ] Datasets without an accession number are only matched by name.
- [ ] References: journal, volume and pages are not compared.
- [ ] Only claims are compared with the cited papers, not every sentence with a citation.
- [ ] Footnotes, equations and text in images are not read.
- [ ] Retractions of the papers in a set come from Europe PMC only. Ask Crossref too.

## 5. Paper tool: ideas

- [ ] Normalise the entities in claims: gene, trait, species, condition. This is close to kgnorm, and the next two points need it.
- [ ] A claims graph for a lab: results nobody has used, and claims the lab builds on that rest on one experiment.
- [ ] Suggest missing links (A affects B, B affects C, nobody looked at A and C). Mark them as hypotheses, record how many were tried,
      and name the test that could prove each wrong.
- [ ] Link results to their data and code, so that a number can be computed again.
- [ ] Reviews: study quality and effect sizes.
- [ ] Publish graphs next to papers: agree on a stable format, and check the rights to the quotes.

## 6. Keystone, Plumbline and Foreman

- [ ] The three packages carry the same store code. Move it to a shared core.
- [ ] `ingest-ontologies`: read a graph from Open Ontologies (Turtle). An idea, not decided.
- [ ] README figure: two divider lines in the box "What Keystone reports" slope slightly.
- [ ] `SUBMISSION.md` still has a placeholder for the video link. Add the link or remove the line.
