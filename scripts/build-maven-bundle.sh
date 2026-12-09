#!/usr/bin/env bash
# Compose selected public declarations and run the existing synthetic verification.
set -Eeuo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PROJECT="${1:?project is required}"
STAGE="$(mktemp -d "${RUNNER_TEMP:-/tmp}/public-seed-XXXXXXXX")"
PROXY_PID=''
stop_proxy() {
  if [[ -n "$PROXY_PID" ]]; then
    kill -TERM "$PROXY_PID" 2>/dev/null || true
    wait "$PROXY_PID"
    PROXY_PID=''
  fi
}
cleanup() {
  stop_proxy || true
  rm -rf "$STAGE"
}
trap cleanup EXIT
python3 "$ROOT/scripts/compose_models.py" "$PROJECT" "$STAGE"
metadata="$(python3 "$ROOT/scripts/compose_models.py" "$PROJECT" --describe)"
readarray -t fields < <(python3 -c 'import json,sys;s=json.loads(sys.argv[1]);print(s["script"]);print(s["archive"])' "$metadata")
[[ ${#fields[@]} -eq 2 ]]
BUILD_SCRIPT="${fields[0]}"
ARCHIVE="${fields[1]}"
PATH_CACHE="${MAVEN_RESOLUTION_CACHE:-$ROOT/.build/central-cache}"
mkdir -p "$PATH_CACHE"
# Lock the dedicated shared cache across local invocations. Hosted runners also serialize restore/save.
exec {cache_lock}>"$PATH_CACHE/.generation.lock"
flock "$cache_lock"
python3 "$ROOT/scripts/central_cache.py" "$PATH_CACHE" "$STAGE/central.port" "$STAGE/transport.json" &
PROXY_PID=$!
for ((attempt=0; attempt<100; attempt++)); do
  [[ ! -s "$STAGE/central.port" ]] || break
  kill -0 "$PROXY_PID" 2>/dev/null || { echo 'Central cache process failed to start' >&2; exit 3; }
  sleep 0.1
done
test -s "$STAGE/central.port"
PORT="$(cat "$STAGE/central.port")"
[[ "$PORT" =~ ^[0-9]+$ ]]
export MAVEN_REPO_CENTRAL="http://127.0.0.1:$PORT/maven2"
# No ambient user/global settings, credentials, private repository or remote mirror.
# Preserve repository ID central so the extracted cache works with standard Maven settings.
cat > "$STAGE/public-settings.xml" <<XML
<settings xmlns="http://maven.apache.org/SETTINGS/1.2.0">
  <mirrors><mirror><id>central</id><mirrorOf>*</mirrorOf>
    <url>$MAVEN_REPO_CENTRAL</url></mirror></mirrors>
</settings>
XML
printf '%s\n' '<settings xmlns="http://maven.apache.org/SETTINGS/1.2.0"/>' > "$STAGE/global-settings.xml"
export MAVEN_ARGS="-C -s $STAGE/public-settings.xml -gs $STAGE/global-settings.xml"
started="$(date +%s)"
bash "$STAGE/$BUILD_SCRIPT"
stop_proxy
(cd "$STAGE/dist" && sha256sum -c "$ARCHIVE.sha256")
test -s "$STAGE/dist/manifest.txt"
source_commit="${GITHUB_SHA:-$(git -C "$ROOT" rev-parse HEAD)}"
printf 'source_commit=%s\ngeneration_elapsed_seconds=%s\n' "$source_commit" \
  "$(( $(date +%s) - started ))" >> "$STAGE/dist/manifest.txt"
python3 - "$STAGE/model-provenance.json" "$STAGE/transport.json" >> "$STAGE/dist/manifest.txt" <<'PY'
import json, sys
for key, path in [('model_provenance', sys.argv[1]), ('resolution_transport', sys.argv[2])]:
    print(key + '=' + json.dumps(json.load(open(path, encoding='utf-8')),
                                 sort_keys=True, separators=(',', ':')))
PY
python3 "$ROOT/scripts/bundle_inventory.py" "$STAGE/dist/$ARCHIVE" >> "$STAGE/dist/manifest.txt"
mkdir -p "$ROOT/dist"
for file in "$ARCHIVE" "$ARCHIVE.sha256" manifest.txt; do
  cp "$STAGE/dist/$file" "$ROOT/dist/$file"
done
