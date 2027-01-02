#!/usr/bin/env bash
# Sends an ingest job's result to tickharbor, with the run's report (datasites run --report) as the body, so an alert
# says whose problem it is. Usage: ping-result.sh <job.status> <report file>; HC_URL comes from the environment.
code=1
[ "$1" = success ] && code=0
if [ -s "$2" ]; then
  body=$(cat "$2")
else
  body="The job ended before it could report: it was cancelled, timed out, or failed while setting up.

Run: $GITHUB_SERVER_URL/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID"
fi
printf '%s\n' "$body" | curl -fsS -m 10 --retry 3 -H 'Content-Type: text/plain; charset=utf-8' --data-binary @- "$HC_URL/$code" || true
