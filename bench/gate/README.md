# Edit gate benchmark

Does an agent write better code when Keystone's edit gate is on? The same model does ten small coding tasks with the
same notes from earlier sessions, in three set-ups:

| Set-up | What the agent gets |
| --- | --- |
| `notes` | The notes as plain text, with the file each came from |
| `memory` | The notes with their current status, and tools to re-check them |
| `gate` | The same as `memory`, and the real Claude Code hook refuses edits that rest on a weak belief |

In six scenarios a note the task depends on is wrong by now, and the truth is in a project file. Four are controls whose
relevant notes are still right, to count false refusals. Hidden tests decide whether the result is right.

## Run it

```bash
pip install anthropic -e '.[dev]' -e keystone-project
python bench/gate/gate_bench.py --agent scripted                          # no key needed: checks the benchmark itself
python bench/gate/gate_bench.py --repeat 1 --price 3 15                   # 30 real runs; --price is US$ per million tokens in/out
python bench/gate/gate_bench.py --repeat 10 --jobs 4 --price 3 15         # continues from the runs you have
```

Put your access in `.env` in the repository root:

- **LiteLLM:** `ANTHROPIC_BASE_URL=<your proxy>`, `ANTHROPIC_API_KEY=<proxy key>`, `KEYSTONE_MODEL=<name in the proxy>`
- **Bedrock:** `CLAUDE_CODE_USE_BEDROCK=1`, the `AWS_*` variables, `KEYSTONE_MODEL=<model or inference profile id>`
- **Anthropic:** `ANTHROPIC_API_KEY`

Every run is stored with its tool calls in `results-<model>.jsonl`, and the summary in the `.md` next to it. Failed
requests are listed, left out of the figures, and tried again next time. `--max-tokens-total` limits the spending of one
command (default 5 million tokens; runs already going finish).

**The agent's code is executed on your machine**, without your keys in its environment but not in a sandbox. Use a
container or a throwaway machine if that matters.

## Reading the result

- `memory` against `gate` shows what *enforcement* adds: both get the same instructions and the same warnings.
- `notes` against `memory` shows what *status* adds.
- The gate makes an agent look; it cannot make it look well. "Confirmed an outdated note as true" counts that.
- A capable model may read the source in every set-up. Then there is no difference to find, and that is a result too.

The scenarios are small and written for this benchmark by the authors of the tool. `run_python` may not change files
here, while in real use a shell command can get past the hook.
