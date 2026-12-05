#!/usr/bin/env bash
# Started detached by the API as user ph. The EXIT trap writes the done line even when a variable
# is unset or Claude Code crashes, so the API always learns the run ended.
set -u
code=1
trap 'ph event done "agent exited" --code "$code"' EXIT
cd "${PH_WORK:-/work}" || exit
# GPU jobs run in the foreground: nothing is left running when claude exits, and each job is
# one tool call in agent.jsonl. The golden run's agent backgrounded ph gpu and waited on a
# Monitor instead; the Bash timeouts are long enough for a chained prep, train and score job.
export CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1
export BASH_DEFAULT_TIMEOUT_MS=1200000 BASH_MAX_TIMEOUT_MS=1500000
# settings.json adds the guard hook, which refuses ssh around ph gpu, the web route around
# ph web, and writes to ph's records or the approved plan.
claude -p "$(cat BRIEF.md)" --output-format stream-json --verbose \
  --model "$PH_MODEL" --max-turns "$PH_MAX_TURNS" --settings /opt/ph/settings.json \
  --dangerously-skip-permissions --disallowedTools "WebFetch,WebSearch,Monitor,TaskStop" \
  2>> agent.err | ph filter-agent >> agent.jsonl
code=${PIPESTATUS[0]}
