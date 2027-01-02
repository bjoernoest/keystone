# Keystone for papers

Give it the draft of a paper. It builds a graph of the claims, the results, the cited papers and the data behind them,
and shows what each claim really rests on.

It finds:

- claims with no result and no citation behind them, and claims that only support each other
- numbers in the abstract that stand nowhere else in the draft
- several references, or a reference and your own result, that rest on the same data
- claims backed by reviews only, and citations of retracted papers
- references that do not exist or have wrong details, and cited papers that do not say what they are cited for (optional)
- the one dataset or result that most claims depend on
- every sentence that needs another look when a figure, a dataset or a cited paper changes

A model reads the text, and you choose which one. It only proposes the parts of the graph. Every claim, result and dataset
must be in the text word for word, or it is thrown away. The scores come from Keystone's analytics core without a model:
the same graph always gives the same report.

## Install

From the root of this repository, with Python 3.11 or newer:

```bash
pip install -e keystone-project -e paper-project
keystone-paper demo
```

The demo uses invented papers and prepared answers, so it needs no model. Open `paper-demo/report.html`.

## Use it with your own model

```bash
# A model on your own computer, with Ollama
keystone-paper read draft.docx --llm ollama --model <name>

# A server of your group: vLLM, LiteLLM, LM Studio, or anything else with an OpenAI-compatible address
keystone-paper read draft.docx --llm openai --base-url http://gpu01:8000/v1 --model <name>

# Your own Claude, through the Claude Code you are signed in to
keystone-paper read draft.docx --llm claude

# The Anthropic API
keystone-paper read draft.docx --llm anthropic --model <name>
```

Keys are read from the environment: `KEYSTONE_PAPER_KEY` for your own server, `OPENAI_API_KEY` for OpenAI only, and
`ANTHROPIC_API_KEY` for the Anthropic API.

The draft can be Word, LaTeX, Markdown or plain text, or the XML of a published article (JATS). `keystone-paper outline draft.docx` shows the sections, references and
citations it recognises, without a model. Look at that first: when a section is missing there, it is missing in the report.

**Where your text goes.** Only to the model you choose, and the program prints the address before it sends anything. With Ollama
or a server in your own network, an unpublished draft stays there. Claude Code runs in an empty folder with its tools switched off.

### Follow the citations

```bash
keystone-paper read draft.docx --llm ollama --model <name> --cited papers/ --check-retractions
```

- `--cited` is a folder with the cited papers (PDF needs `pdftotext`, or Word, LaTeX, Markdown, text). The program reads which data
  each of them rests on. Files are matched by title or DOI, or by name: `12.pdf` is reference 12, `smith2020.pdf` is that BibTeX key.
- `--check-retractions` sends the DOIs in your reference list to Crossref. It is off unless you ask for it.

### Check the citations

```bash
# Is every reference real and right? No model needed.
keystone-paper references draft.docx

# Also: does each cited paper say what you cite it for?
keystone-paper read draft.docx --llm ollama --model <name> --check-citations
```

**The reference.** Title, first author and year are compared with the record in Crossref. You see DOIs that do not exist, DOIs that
belong to another paper, wrong details, and references that nobody has registered. "Not found" does not mean invented: books, theses and
older papers are often missing from Crossref. Journal, volume and pages are not compared.

**The content.** For each claim, the program finds the cited paper's text: your own file in `--cited` first, then the open-access full text
in Europe PMC, then the abstract. Your model compares the two, and the report shows both sentences side by side:

| Verdict | Meaning |
|---|---|
| says so | the cited paper supports it |
| says something different | another species, a weaker effect, only a correlation |
| contradicts it | the cited paper says the opposite |
| could not check | no free text, nothing found, or the model gave no sentence that stands in the paper |

A verdict without a word-for-word sentence from the cited paper is not accepted. A citation that fails no longer counts as support, and the
report shows how much evidence the claim has left. If you disagree, choose "Count it anyway" in `report.html`.
When the full text was read and the sentence cites only that paper, a percentage or decimal number missing there is reported too.

This sends your reference list to Crossref, doi.org, Europe PMC and PubMed Central. Your own sentences go only to the model you chose. The check also covers
retractions. It asks the model about once per cited paper, so it takes longer.

### Without these

Without the text of a cited paper, the data behind it is **unknown**, and the report says so instead of guessing. Four citations with
unknown data show as "1 to 4" independent sources.

## Correct the graph

The links between claims and evidence are the model's reading of your paper. In `report.html` you can confirm, remove and add links,
then download the corrected graph and score it again. No model is needed:

```bash
keystone-paper score paper-graph.json --draft draft.docx
```

`paper-graph.json` is plain JSON, so you can also edit it by hand. Mistakes in it are reported with the name of the item.
Add `--db paper.rl` to save the graph as a Relate database for your own queries.

## After a change

```bash
keystone-paper recheck paper-graph.json "Figure 3"
```

This lists every claim and result that rests on Figure 3. It also works with a table, a dataset, a result (`R4`) or a reference (`ref12`).

## Start from a list of DOIs

```bash
# What is available, and how much text is it? No model needed.
keystone-paper collect dois.txt --out roots/

# Read them, build a graph of each, and join them
keystone-paper collect dois.txt --out roots/ --llm openai --base-url http://gpu01:8000/v1 --model <name>
```

`dois.txt` can be a plain list, BibTeX or CSV, or you give the DOIs on the command line. The papers come from the open-access part of
Europe PMC, or from PubMed Central when Europe PMC fails on one. Papers that are not there are listed with the reason. For those, run `read` on your own copy and add its folder with `combine`.

Each paper gets a folder with its text (`paper.xml`), graph and report. The joined graph and report are in `roots/together/`. When a run stops,
start the same command again: finished papers are not fetched or read twice. To read one again, for example with another model, delete its
`paper-graph.json`.

Start with two or three papers and look at their reports before you run fifty. The first command shows the amount of text, which the model
reads about once, plus a second, shorter request to link claims and results.

## Join several papers

```bash
keystone-paper combine paperA/ paperB/ paperC/ --out together/
```

Give it the `paper-graph.json` of each paper, or the folders they are in. The report shows what you cannot see in one paper: claims that
several papers make but that lead back to one dataset, papers that say the opposite, and which dataset many claims depend on.

**Joined without asking,** because the identity is public:
- cited papers with the same DOI
- datasets with the same accession number, such as GSE, PRJEB or PXD numbers, or the same DOI
- a cited paper that is itself in the set, by DOI or title. It then rests on its own results and data, and a retraction reaches the papers that cite it.

**Only suggested,** because a wrong match makes evidence look stronger or weaker than it is:
- datasets and references with similar names
- claims of different papers that say the same, or the opposite

You decide in `report.html`, download the graph and run `keystone-paper score`. Until then nothing is joined, and the lower number of
independent sources counts data that may be the same only once.

Claims are compared by their words. With `--llm` (the same choices as for `read`) your model sorts the candidates into same, opposite and
different. It only proposes; the decision stays yours.

Give a published paper its DOI with `read ... --doi 10.1234/abc`, so that other papers can be joined to it. When you add papers later, run
`combine` again with `--update`: your decisions on matches are kept. Other corrections belong in the graph of the single paper.

To publish a graph next to a paper, use `paper-graph.json`. It is plain text, and it holds quotes from the paper, so check that you may share them.

## Draft a review

```bash
# Structure, tables, disagreements, gaps and references. No model needed.
keystone-paper review roots/together/ --title "Deep roots and drought"

# The same, with text
keystone-paper review roots/together/ --title "Deep roots and drought" --llm ollama --model <name> --out review/
```

Decide on the possible matches in `report.html` first. Otherwise the same claim appears once for each paper.

The evidence counts, disagreements, gaps and references are computed. The model sorts the claims into themes and words them. Each sentence must
pass before it gets into the text:

1. It names the claims it rests on, and every number in it stands in those claims or their results.
2. In a second request, which sees only the sentence and its claims, the model confirms that the sentence says no more than they do.

Use a second model for that check when you can, for example `--check-model <other name>` on the same server. Add `--check-llm` and
`--check-base-url` when it is somewhere else.

Sentences that fail are listed at the end with the reason. A claim that a paper only repeats from elsewhere is cited to the original,
marked as not read.

When new papers are in the graph, see which sentences need another look:

```bash
keystone-paper review roots/together/ --check review/review.json
```

It lists sentences whose claim has more or fewer independent sources than before, is now disputed, or is gone, and claims that are new.
This needs no model.

This is a draft for somebody who knows the field. It covers the papers you gave it, and it does not judge study quality or compare effect sizes.

## The graph

```
Claim  --SUPPORTED_BY-->  Result, cited paper, or another claim
Result, cited paper  --USES-->  Dataset
Result  --SHOWN_IN-->  Figure or table
```

"Independent sources" is the number of separate paths from a claim to different data. Evidence that ends in the same dataset counts once.

## Limits

- It does not judge whether a claim is true, and it does not check statistics, images or plagiarism.
- The quote check proves that a sentence is in your draft. It does not prove that the model linked it to the right evidence,
  or that the model found every claim. Small models miss more.
- This version has not been measured on real papers yet. Before you rely on a model, map one paper by hand and compare.
- Two datasets count as independent when they have different names. When the same data has two names, add the second one to
  `"aliases"` of the first in `paper-graph.json`, or link the paper to the right dataset in the report.
- The number check compares the abstract with the whole text. It does not notice a number that also appears elsewhere in another meaning.
- Every citation in the sentence of a claim counts as support unless the model says it was cited for another reason.
- The comparison with cited papers is the model's judgement, and it has not been measured yet. Read the two sentences before you change a citation.
  Only claims in the graph are compared, not every sentence with a citation.
- Most papers outside open access are compared by their abstract. An abstract can support a claim, but it cannot show that a paper lacks it.
- A claim that two papers put in very different words is not suggested as a match, also not with `--llm`: a shared word or two is needed to become a candidate.
- Two papers can use different parts of one public dataset. They are then counted as one source.
- In a review, one model writes and checks unless you name a second one with `--check-model`. It can miss its own mistakes, so read the table
  under each section next to the text.
- Footnotes, equations and text inside images are not read.
