#!/usr/bin/env bash
# Start the Splunk container the integration jobs test against and wait for splunkd.
# host.docker.internal is the runner, where tests start their mock upstreams.
# Usage: SPLUNK_IMAGE=splunk/splunk:<tag> SPLUNK_PASSWORD=... tests/integration/start_splunk.sh
set -euo pipefail
: "${SPLUNK_IMAGE:?set SPLUNK_IMAGE}"
: "${SPLUNK_PASSWORD:?set SPLUNK_PASSWORD}"
echo "Splunk image: $SPLUNK_IMAGE"
docker run -d --name splunk \
  -p 8089:8089 \
  --add-host host.docker.internal:host-gateway \
  -e SPLUNK_GENERAL_TERMS=--accept-sgt-current-at-splunk-com \
  -e SPLUNK_START_ARGS=--accept-license \
  -e SPLUNK_PASSWORD \
  "$SPLUNK_IMAGE"
echo "Waiting for splunkd to become healthy..."
for i in $(seq 1 60); do
  code=$(curl -k -s -o /dev/null -w "%{http_code}" -u "admin:$SPLUNK_PASSWORD" \
    https://localhost:8089/services/server/info 2>/dev/null || true)
  echo "  [$((i*10))s] server/info -> $code"
  [ "$code" = "200" ] && { echo "splunkd up"; exit 0; }
  sleep 10
done
echo "splunkd never became healthy" >&2
exit 1
