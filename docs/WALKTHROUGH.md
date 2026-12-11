# Walkthrough

A guided tour of the live dashboard. It takes about five minutes. For how to read each panel, see
[VIDEO_SCRIPT.md](VIDEO_SCRIPT.md).

## Start it

```bash
python demo/live.py --scenario migrate --open
```

This serves a legacy app, written for LangGraph 0.2.76, at `http://127.0.0.1:8765`. The first run
downloads the LangGraph wheels, so you need network access once.

## What you will see

Three panels, side by side: Plumbline (what the agent knows and what it rests on), Keystone (how well
that is supported) and Foreman (the plan and the gate). Four beliefs, one per affected file, start
out fine and the gate says `VERIFY` because nothing has been checked yet.

## Try it

1. **Run the agent.** The 1.0 files replace the old ones. Plumbline re-hashes every source and marks
   the memories that rest on a changed file as stale. Keystone re-scores what is left and files a
   question for each weak belief. The gate says `VERIFY`.
2. **Watch the checks.** The app's own tests run against LangGraph 1.0 with deprecation warnings as
   errors. All four fail, and the gate says `REPLAN`.
3. **Watch the fix.** The agent ports the four files. The tests pass. Each fixed file gets a new belief
   that rests on the new code, so it shows as `thin` (one line of evidence), not as solid.
4. **See the result.** The gate says `ACT`.

Other buttons: **Only swap the files** does step 1 and stops, so you can use **Re-verify** and
**Approve anyway** on each card by hand. **Reset** starts over. **Run the LLM agent** lets a real model
do the migration through the same tools; it needs a key, see the README.

## Other things to run

```bash
python demo/run_all.py                    # the gate changes its mind, in the terminal (about 10 s)
python demo/langgraph_upgrade/run.py      # real LangGraph 0.6.11 to 1.0.0, in the terminal
python demo/langgraph_upgrade/migrate.py  # the legacy 0.2.76 app, found from an API diff
python demo/live.py --open                # the 0.6 to 1.0 app instead of the legacy one
```

`demo/keystone-dashboard.html` is a static copy of the dashboard, and
`keystone-project/examples/keystone-viewer.html` shows the Keystone scenes, including the case of five
citations that are really one source.

## Limits

- Foreman's plan graph is in memory. Only Plumbline and Keystone store their graphs in Relate files.
- The three packages carry duplicate store code. A shared core is a next step.
- The app being upgraded is a small one written for the demo.
- The API diff cannot see a parameter removed from a function that accepts `**kwargs`. The app's own
  tests catch it.
