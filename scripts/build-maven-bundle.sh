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
readarray -t fields < <(python3 -c 'import json,sys;s=json.loads(sys.argv[1]);print(s["script"]);print(s["archive"]);print("true" if s.get("resolution_recipe") is True else "false")' "$metadata")
[[ ${#fields[@]} -eq 3 ]]
BUILD_SCRIPT="${fields[0]}"
ARCHIVE="${fields[1]}"
RECIPE_ENABLED="${fields[2]}"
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
unset DEVKIT_SEED_ONLY DEVKIT_DEFER_OFFLINE_VERIFY DEVKIT_VERIFY_EXISTING_ARCHIVE
export DEVKIT_BUNDLE_REPOSITORY="$STAGE/maven-repository"
mkdir -p "$DEVKIT_BUNDLE_REPOSITORY"
source_commit="${GITHUB_SHA:-$(git -C "$ROOT" rev-parse HEAD)}"
recipe="$PATH_CACHE/entries/.recipes/$PROJECT-$source_commit.json"
generation_mode=full-resolution
if [[ "$RECIPE_ENABLED" == true && -f "$recipe" ]]; then
  if python3 "$ROOT/scripts/cache_recipe.py" restore "$recipe" "$PROJECT" "$source_commit" \
    "$DEVKIT_BUNDLE_REPOSITORY" --base-url "$MAVEN_REPO_CENTRAL"; then
    generation_mode=restored-closure
    mkdir -p "$STAGE/dist"
    tar -czf "$STAGE/dist/$ARCHIVE" -C "$STAGE" maven-repository
    (cd "$STAGE/dist" && sha256sum "$ARCHIVE" > "$ARCHIVE.sha256")
  else
    status=$?
    [[ "$status" == 3 ]] || exit "$status"
  fi
fi
if [[ "$generation_mode" == full-resolution ]]; then
  # Resolve selected source models and inherited probes in a new repository.
  python3 "$ROOT/scripts/shared_contracts.py" resolve "$PROJECT" \
    "$DEVKIT_BUNDLE_REPOSITORY" "$STAGE/shared-online"
  if [[ "$RECIPE_ENABLED" == true ]]; then
    DEVKIT_DEFER_OFFLINE_VERIFY=1 bash "$STAGE/$BUILD_SCRIPT"
  else
    bash "$STAGE/$BUILD_SCRIPT"
  fi
fi
echo "Generation mode: $generation_mode; archive prepared in $(( $(date +%s) - started )) s"
# Stop the transport before proving the outgoing bytes offline. The canonical
# oracle is independently extracted from pinned source, not the generated seed.
stop_proxy
python3 - "$STAGE/transport.json" <<'PYTRANSPORT'
import json, sys
metrics = json.load(open(sys.argv[1]))
if metrics['repeated_completed_artifact_downloads'] or metrics['max_completed_downloads_per_artifact'] > 1:
    raise SystemExit('Repeated completed download of an immutable artifact in one generation')
print('Unique completed artifact downloads:', metrics['unique_artifacts_downloaded'])
PYTRANSPORT
(cd "$STAGE/dist" && sha256sum -c "$ARCHIVE.sha256")
if [[ "$RECIPE_ENABLED" == true ]]; then
  # The two proofs independently extract the exact outgoing archive; neither
  # process writes to the other repository or uses the stopped transport.
  proof_started="$(date +%s)"
  ( set -e; DEVKIT_VERIFY_EXISTING_ARCHIVE=1 bash "$STAGE/$BUILD_SCRIPT";
    echo "Consumer offline archive verification: PASS in $(( $(date +%s) - proof_started )) s" ) &
  consumer_pid=$!
  ( set -e; python3 "$ROOT/scripts/shared_contracts.py" verify "$PROJECT" \
      "$STAGE/dist/$ARCHIVE" "$STAGE/shared-extracted";
    echo "Canonical offline archive verification: PASS in $(( $(date +%s) - proof_started )) s" ) &
  canonical_pid=$!
  consumer_status=0; canonical_status=0
  wait "$consumer_pid" || consumer_status=$?
  wait "$canonical_pid" || canonical_status=$?
  if (( consumer_status != 0 || canonical_status != 0 )); then
    echo "Offline verification failed: consumer=$consumer_status canonical=$canonical_status" >&2
    exit 1
  fi
else
  python3 "$ROOT/scripts/shared_contracts.py" verify "$PROJECT" \
    "$STAGE/dist/$ARCHIVE" "$STAGE/shared-extracted"
fi
test -s "$STAGE/dist/manifest.txt"
python3 - "$STAGE/shared-extracted/canonical-verification.json" >> "$STAGE/dist/manifest.txt" <<'PYVERIFY'
import json, sys
print('canonical_contract=' + json.dumps(json.load(open(sys.argv[1])), sort_keys=True, separators=(',', ':')))
PYVERIFY
archive_digest="$(sha256sum "$STAGE/dist/$ARCHIVE" | cut -d' ' -f1)"
printf 'bundle_project=%s\nbundle_archive_sha256=%s\nsource_commit=%s\ngeneration_elapsed_seconds=%s\n' "$PROJECT" "$archive_digest" "$source_commit" \
  "$(( $(date +%s) - started ))" >> "$STAGE/dist/manifest.txt"
python3 - "$STAGE/model-provenance.json" "$STAGE/transport.json" >> "$STAGE/dist/manifest.txt" <<'PY'
import json, sys
for key, path in [('model_provenance', sys.argv[1]), ('resolution_transport', sys.argv[2])]:
    print(key + '=' + json.dumps(json.load(open(path, encoding='utf-8')),
                                 sort_keys=True, separators=(',', ':')))
PY
python3 "$ROOT/scripts/bundle_inventory.py" "$STAGE/dist/$ARCHIVE" --transport "$STAGE/transport.json" >> "$STAGE/dist/manifest.txt"
printf 'resolution_generation_mode=%s\n' "$generation_mode" >> "$STAGE/dist/manifest.txt"
python3 "$ROOT/scripts/validate_bundle.py" "$PROJECT" "$STAGE/dist/$ARCHIVE" "$source_commit"
if [[ "$RECIPE_ENABLED" == true && "$generation_mode" == full-resolution ]]; then
  if python3 "$ROOT/scripts/cache_recipe.py" capture "$recipe" "$PROJECT" "$source_commit" "$STAGE/dist/$ARCHIVE"; then
    printf 'resolution_recipe_written=true\n' >> "$STAGE/dist/manifest.txt"
  else
    status=$?
    [[ "$status" == 3 ]] || exit "$status"
  fi
fi
mkdir -p "$ROOT/dist"
for file in "$ARCHIVE" "$ARCHIVE.sha256" manifest.txt; do
  cp "$STAGE/dist/$file" "$ROOT/dist/$file"
done
