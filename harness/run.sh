#!/usr/bin/env bash
# Started by the API in the track's workspace container, as user ph (docker exec -d). The EXIT trap
# writes the done line even when a variable is unset or Claude Code crashes, so the API always learns the run ended.
set -u
code=1
trap 'atelier event done "agent exited" --code "$code"' EXIT
cd "${PH_WORK:-/work}" || exit
# GPU jobs run in the foreground: nothing is left running when claude exits, and each job is
# one tool call in agent.jsonl. The golden run's agent backgrounded atelier gpu and waited on a
# Monitor instead; the Bash timeouts are long enough for a chained prep, train and score job.
export CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1
export BASH_DEFAULT_TIMEOUT_MS=1200000 BASH_MAX_TIMEOUT_MS=1500000
# settings.json adds the guard hook, which refuses ssh around atelier gpu, the web route around
# atelier web, and writes to atelier's records or the approved plan.
if [ "${PH_HARNESS:-claude}" = pi ]; then
  # pi reads its models from the agent directory, which must be writable; the gateway's address
  # and the token's variable come in models.json. pi has no guard hook: the job and data tokens
  # hold whatever the guard would steer. It has no max-turns flag either, so a pi track is bounded
  # by the run's wall clock and its token limit; PH_MAX_TURNS reaches only Claude Code. Its bash
  # tool has no default timeout, so the 20-minute atelier gpu and wait-data calls need no setting.
  # PI_OFFLINE stops pi's own update and tool-download calls; its model calls still go out.
  export PI_OFFLINE=1
  mkdir -p "$HOME/.pi/agent" && cp "${PH_PI_MODELS:-/opt/ph/pi-models.json}" "$HOME/.pi/agent/models.json"
  # pi exits 0 after its model calls fail (a 429 is retried three times over about 15 s, a 403
  # not at all), so the filter's status, 1 when the last call failed, counts when pi's is 0.
  pi --mode json --no-session --provider atelier --model "$PH_MODEL" "$(cat BRIEF.md)" \
    2>> agent.err | atelier filter-agent >> agent.jsonl 2>> agent.err
  status=("${PIPESTATUS[@]}")
  code=${status[0]}
  [ "$code" = 0 ] && code=${status[1]}
else
  claude -p "$(cat BRIEF.md)" --output-format stream-json --verbose \
    --model "$PH_MODEL" --max-turns "$PH_MAX_TURNS" --settings /opt/ph/settings.json \
    --dangerously-skip-permissions --disallowedTools "WebFetch,WebSearch,Monitor,TaskStop" \
    2>> agent.err | atelier filter-agent >> agent.jsonl
  code=${PIPESTATUS[0]}
fi
