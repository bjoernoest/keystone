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

The demo uses an invented paper and prepared answers, so it needs no model. Open `paper-demo/report.html`.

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

The draft can be Word, LaTeX, Markdown or plain text. `keystone-paper outline draft.docx` shows the sections, references and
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

This sends your reference list to Crossref, doi.org and Europe PMC. Your own sentences go only to the model you chose. The check also covers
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
- Footnotes, equations and text inside images are not read.
