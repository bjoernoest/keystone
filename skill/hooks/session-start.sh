#!/usr/bin/env bash
# Claude Code SessionStart hook for Plumbline. Whatever this prints is added to the
# agent's context, so it learns which memories went stale since the last session.
#   PLUMBLINE_STORE  store file (default: .plumbline/memory.rl)
#   PLUMBLINE_BIN    command that runs the plumbline CLI (default: plumbline)
STORE="${PLUMBLINE_STORE:-.plumbline/memory.rl}"
PLUMBLINE="${PLUMBLINE_BIN:-plumbline}"
[ -f "$STORE" ] || exit 0

out=$($PLUMBLINE --store "$STORE" check 2>&1)
code=$?
if [ "$code" -eq 5 ]; then
  # The Plumbline MCP server already holds the store (it is the only writer).
  echo "Plumbline: before relying on any memory, call the plumbline \`check\` tool and re-check what it reports as stale."
  exit 0
fi
if [ "$code" -ne 0 ]; then
  echo "Plumbline: memory check failed ($out). Treat remembered facts as unverified."
  exit 0
fi
echo "Plumbline memory check at session start:"
echo "$out"

handoff=$($PLUMBLINE --store "$STORE" handoffs --limit 1 2>/dev/null)
if [ -n "$handoff" ] && [ "$handoff" != "No handoffs." ]; then
  echo
  echo "Latest handoff:"
  echo "$handoff"
fi
questions=$($PLUMBLINE --store "$STORE" questions 2>/dev/null)
if [ -n "$questions" ] && [ "$questions" != "No open questions." ]; then
  echo
  echo "Open questions:"
  echo "$questions"
fi
