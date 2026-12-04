#!/usr/bin/env bash
# Independent public-only dependency graph. Never fetch private source or plugins.
set -Eeuo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BASE="$(mktemp -d)"
trap 'rm -rf "$BASE"' EXIT
REPOSITORY="$BASE/maven-repository"
SEED="$BASE/seed"
DIST="$ROOT/dist"
mkdir -p "$REPOSITORY" "$SEED/src/main/java/dev/offline/cache" \
  "$SEED/src/test/java/dev/offline/cache" "$DIST"
java -version 2>&1 | grep -Eq 'version "25([.+-]|")' || { echo 'Java 25 required' >&2; exit 2; }
mvn -version | grep -Fq 'Apache Maven 3.10.2' || { echo 'Maven 3.10.2 required' >&2; exit 2; }
cp "$ROOT/pom-agent-invoker.xml" "$SEED/pom.xml"
# The public compiler lifecycle used by the local CI overlay differs from
# the application's managed version. Exercise both from the outgoing cache.
sed 's|<version>3.16.0</version>|<version>3.15.0</version>|' "$SEED/pom.xml" > "$SEED/ci-overlay-pom.xml"
grep -Fq '<version>3.15.0</version>' "$SEED/ci-overlay-pom.xml"
cat > "$SEED/src/main/java/dev/offline/cache/JsonProbe.java" <<'JAVA'
package dev.offline.cache;
import com.fasterxml.jackson.databind.json.JsonMapper;
public final class JsonProbe {
    private JsonProbe() { }
    public static int count() throws java.io.IOException {
        return JsonMapper.builder().build().readTree("{\"count\":7}").path("count").intValue();
    }
}
JAVA
cat > "$SEED/src/test/java/dev/offline/cache/JsonProbeTest.java" <<'JAVA'
package dev.offline.cache;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.assertEquals;
class JsonProbeTest {
    @Test void resolvesJackson() throws java.io.IOException {
        assertEquals(7, JsonProbe.count());
    }
}
JAVA
cat > "$SEED/src/test/java/dev/offline/cache/JsonProbeIT.java" <<'JAVA'
package dev.offline.cache;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.assertEquals;
class JsonProbeIT {
    @Test void resolvesFailsafe() throws java.io.IOException {
        assertEquals(7, JsonProbe.count());
    }
}
JAVA
cd "$SEED"
DEPENDENCY=org.apache.maven.plugins:maven-dependency-plugin:3.11.0
mvn_seed() { mvn -B -ntp "-Dmaven.repo.local=$REPOSITORY" "$@"; }
resolve_public_support() {
    local coordinate
    for coordinate in \
      org.apache.maven:maven-plugin-api:3.10.2 \
      org.apache.maven:maven-core:3.10.2 \
      org.junit.platform:junit-platform-launcher:6.1.2 \
      org.codehaus.plexus:plexus-utils:3.6.0 \
      com.google.code.gson:gson:2.14.0; do
        "$@" "$DEPENDENCY:get" "-Dartifact=$coordinate" -Dtransitive=true
    done
}
verify_seed() {
    "$@" clean verify
    test -s "$SEED/target/surefire-reports/TEST-dev.offline.cache.JsonProbeTest.xml"
    test -s "$SEED/target/failsafe-reports/TEST-dev.offline.cache.JsonProbeIT.xml"
    test -s "$SEED/target/site/jacoco/jacoco.xml"
    "$@" org.apache.maven.plugins:maven-checkstyle-plugin:3.6.0:checkstyle \
      org.apache.maven.plugins:maven-pmd-plugin:3.28.0:pmd \
      org.apache.maven.plugins:maven-pmd-plugin:3.28.0:cpd \
      com.github.spotbugs:spotbugs-maven-plugin:4.10.5.0:spotbugs
    "$@" "$DEPENDENCY:tree"
    "$@" install -DskipTests
}
verify_overlay_seed() {
    # Independently exercise the additional public test-plugin versions required
    # by the locally installed CI tooling, not just the application POM defaults.
    "$@" -f "$SEED/ci-overlay-pom.xml" -Dsurefire.version=3.5.6 clean verify
    test -s "$SEED/target/surefire-reports/TEST-dev.offline.cache.JsonProbeTest.xml"
    test -s "$SEED/target/failsafe-reports/TEST-dev.offline.cache.JsonProbeIT.xml"
    test -s "$SEED/target/site/jacoco/jacoco.xml"
}
mvn_seed -U "$DEPENDENCY:go-offline"
mvn_seed "$DEPENDENCY:resolve-plugins"
resolve_public_support mvn_seed
verify_seed mvn_seed
mvn_seed -U -f "$SEED/ci-overlay-pom.xml" -Dsurefire.version=3.5.6 "$DEPENDENCY:go-offline"
mvn_seed -f "$SEED/ci-overlay-pom.xml" -Dsurefire.version=3.5.6 "$DEPENDENCY:resolve-plugins"
verify_overlay_seed mvn_seed
# Explicitly resolve the Maven defaults used by a minimal POM with no plugin management.
mkdir -p "$BASE/default-seed"
cat > "$BASE/default-seed/pom.xml" <<'POM'
<project xmlns="http://maven.apache.org/POM/4.0.0"><modelVersion>4.0.0</modelVersion>
<groupId>dev.offline.cache</groupId><artifactId>lifecycle-seed</artifactId><version>1.0.0</version>
<properties><maven.compiler.release>25</maven.compiler.release></properties></project>
POM
(cd "$BASE/default-seed" && mvn_seed "$DEPENDENCY:go-offline" && mvn_seed clean install)
find "$REPOSITORY" -type f -name '*.lastUpdated' -delete
BUNDLE="$DIST/agent-invoker-maven-repository-offline.tar.gz"
tar -czf "$BUNDLE" -C "$BASE" maven-repository
(cd "$DIST" && sha256sum "$(basename "$BUNDLE")" > "$(basename "$BUNDLE").sha256")
# Prove the actual outgoing archive is self-contained, not the populated seed cache.
VERIFY_DIR="$BASE/extracted"
mkdir -p "$VERIFY_DIR"
(cd "$DIST" && sha256sum -c "$(basename "$BUNDLE").sha256")
tar -xzf "$BUNDLE" -C "$VERIFY_DIR"
mvn_offline() { mvn -B -ntp -o "-Dmaven.repo.local=$VERIFY_DIR/maven-repository" "$@"; }
resolve_public_support mvn_offline
verify_seed mvn_offline
verify_overlay_seed mvn_offline
(cd "$BASE/default-seed" && mvn_offline clean install)
# Validate the exact public coordinates inside the outgoing archive, including
# the support graph needed locally by the separately supplied private plugin.
while read -r artifact; do
    test -s "$VERIFY_DIR/maven-repository/$artifact" || {
        echo "Missing public artifact: $artifact" >&2
        exit 3
    }
done <<'ARTIFACTS'
com/fasterxml/jackson/core/jackson-databind/2.23.0/jackson-databind-2.23.0.jar
org/junit/jupiter/junit-jupiter/6.1.3/junit-jupiter-6.1.3.jar
org/junit/platform/junit-platform-launcher/6.1.2/junit-platform-launcher-6.1.2.jar
org/apache/maven/plugins/maven-compiler-plugin/3.16.0/maven-compiler-plugin-3.16.0.jar
org/apache/maven/plugins/maven-compiler-plugin/3.15.0/maven-compiler-plugin-3.15.0.jar
org/apache/maven/plugins/maven-surefire-plugin/3.6.1/maven-surefire-plugin-3.6.1.jar
org/apache/maven/plugins/maven-failsafe-plugin/3.6.1/maven-failsafe-plugin-3.6.1.jar
org/apache/maven/plugins/maven-surefire-plugin/3.5.6/maven-surefire-plugin-3.5.6.jar
org/apache/maven/plugins/maven-failsafe-plugin/3.5.6/maven-failsafe-plugin-3.5.6.jar
org/jacoco/jacoco-maven-plugin/0.8.15/jacoco-maven-plugin-0.8.15.jar
com/puppycrawl/tools/checkstyle/14.3.0/checkstyle-14.3.0.jar
org/apache/maven/plugins/maven-pmd-plugin/3.28.0/maven-pmd-plugin-3.28.0.jar
com/github/spotbugs/spotbugs-maven-plugin/4.10.5.0/spotbugs-maven-plugin-4.10.5.0.jar
com/google/code/gson/gson/2.14.0/gson-2.14.0.jar
org/codehaus/plexus/plexus-utils/3.6.0/plexus-utils-3.6.0.jar
ARTIFACTS
test ! -e "$VERIFY_DIR/maven-repository/ai/sixme"
cat > "$DIST/manifest.txt" <<'MANIFEST'
source=public_synthetic_dependency_coordinates_only
project=agent-invoker
java_major=25
maven_version=3.10.2
jackson_databind_version=2.23.0
junit_jupiter_version=6.1.3
maven_compiler_plugin_version=3.16.0
maven_surefire_version=3.6.1
maven_failsafe_version=3.6.1
public_ci_overlay_surefire_failsafe_version=3.5.6
public_ci_overlay_compiler_version=3.15.0
public_ci_overlay_offline_verification=PASS
jacoco_version=0.8.15
checkstyle_version=14.3.0
maven_checkstyle_plugin_version=3.6.0
maven_pmd_plugin_version=3.28.0
spotbugs_maven_plugin_version=4.10.5.0
synthetic_junit_and_failsafe=PASS
public_quality_tool_execution=PASS
offline_extracted_bundle_verification=PASS
private_ci_common_plugin=NOT_INCLUDED
private_project_compilation=NOT_TESTED
external_integrations=NOT_TESTED
MANIFEST
echo "Verified public offline Maven cache: $BUNDLE"
