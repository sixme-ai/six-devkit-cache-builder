#!/usr/bin/env bash
# Prepare public Maven dependencies without any private source checkout.
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TEMP_BASE="$(mktemp -d "${RUNNER_TEMP:-/tmp}/aquifer-cache-XXXXXXXX")"
trap 'rm -rf "$TEMP_BASE"' EXIT
REPOSITORY="$TEMP_BASE/maven-repository"
WORKSPACE="$TEMP_BASE/maven-offline-seed"
DIST="$ROOT/dist"
mkdir -p "$REPOSITORY" "$WORKSPACE" "$DIST"

if ! java -version 2>&1 | grep -Eq 'version "25([.+-]|\")'; then
  echo 'ERROR: JDK 25 is required.' >&2
  exit 2
fi
if ! mvn -version | grep -Fq 'Apache Maven 3.10.2'; then
  echo 'ERROR: Maven 3.10.2 is required.' >&2
  exit 2
fi

cp "$ROOT/pom.xml" "$WORKSPACE/pom.xml"
mkdir -p "$WORKSPACE/src/main/java/dev/offline/cache" \
         "$WORKSPACE/src/test/java/dev/offline/cache"
cat > "$WORKSPACE/src/main/java/dev/offline/cache/Seed.java" <<'JAVA'
package dev.offline.cache;

public final class Seed {
    private Seed() { }

    public static int twice(int value) {
        return value * 2;
    }
}
JAVA
cat > "$WORKSPACE/src/test/java/dev/offline/cache/OfflineCacheTest.java" <<'JAVA'
package dev.offline.cache;

import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.assertEquals;

class OfflineCacheTest {
    @Test
    void testJUnitProvider() {
        assertEquals(4, Seed.twice(2));
    }
}
JAVA
cat > "$WORKSPACE/src/test/java/dev/offline/cache/OfflineCacheIT.java" <<'JAVA'
package dev.offline.cache;

import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.assertTrue;

class OfflineCacheIT {
    @Test
    void testFailsafeProvider() {
        assertTrue(Seed.twice(3) == 6);
    }
}
JAVA

cd "$WORKSPACE"
mvn_seed() { mvn -B -ntp "-Dmaven.repo.local=$REPOSITORY" "$@"; }
P='offline-quality,postgresql-migration-verification'

printf '\n== Downloading Maven dependency and plugin graph ==\n'
# Resolve all project scopes, but never the parent's entire pluginManagement.
DEPENDENCY=org.apache.maven.plugins:maven-dependency-plugin:3.11.0
PLUGINS=maven-clean-plugin,maven-resources-plugin,maven-compiler-plugin,maven-surefire-plugin,maven-jar-plugin,maven-failsafe-plugin,maven-install-plugin,maven-deploy-plugin,maven-dependency-plugin,jacoco-maven-plugin,maven-checkstyle-plugin,maven-pmd-plugin,spotbugs-maven-plugin,spring-boot-maven-plugin,flyway-maven-plugin
mvn_seed -U -P"$P" "$DEPENDENCY:resolve" -DincludeScope=test
mvn_seed -P"$P" "$DEPENDENCY:resolve-plugins" "-DincludeArtifactIds=$PLUGINS"

printf '\n== Exercising compiler, JUnit, Surefire, Failsafe, JaCoCo ==\n'
mvn_seed -P"$P" clean verify

printf '\n== Exercising Checkstyle, PMD, CPD and SpotBugs ==\n'
mvn_seed -P"$P" checkstyle:checkstyle pmd:pmd pmd:cpd spotbugs:spotbugs

printf '\n== Exercising Flyway Maven plugin without database connectivity ==\n'
mvn_seed org.apache.maven.plugins:maven-help-plugin:3.6.0:describe -Dplugin=org.flywaydb:flyway-maven-plugin:13.13.0 -Dgoal=migrate -Ddetail=false

printf '\n== Verifying the same operations in Maven offline mode ==\n'
mvn_seed -o -P"$P" clean verify
mvn_seed -o -P"$P" checkstyle:checkstyle pmd:pmd pmd:cpd spotbugs:spotbugs
mvn_seed -o org.apache.maven.plugins:maven-help-plugin:3.6.0:describe -Dplugin=org.flywaydb:flyway-maven-plugin:13.13.0 -Dgoal=migrate -Ddetail=false

find "$REPOSITORY" -name '*.lastUpdated' -type f -delete
# These managed plugins are not used by this seed. Reject pollution rather than pruning transitive dependencies.
for artifact in kotlin-maven-plugin hibernate-maven-plugin liquibase-maven-plugin jooq-codegen-maven native-maven-plugin protobuf-maven-plugin; do
  unexpected="$(find "$REPOSITORY" -type f -name "$artifact-*.jar" -print -quit)"
  if [[ -n "$unexpected" ]]; then
    echo "Unexpected unrelated managed plugin: $unexpected" >&2
    exit 3
  fi
done
printf '\nLargest JAR groups (bytes):\n'
find "$REPOSITORY" -type f -name '*.jar' -printf '%P\t%s\n' | awk -F '\t' '{n=split($1,p,"/"); g=p[1]; for(j=2;j<=n-3;j++) g=g"/"p[j]; bytes[g]+=$2} END {for(g in bytes) print bytes[g],g}' | sort -nr | sed -n '1,20p'
CACHE_JAR_COUNT="$(find "$REPOSITORY" -type f -name '*.jar' -printf '.' | wc -c | tr -d ' ')"
CACHE_FILE_BYTES="$(find "$REPOSITORY" -type f -printf '%s\n' | awk '{n+=$1} END {printf "%.0f\n",n}')"
BUNDLE="$DIST/six-aquifer-maven-repository-offline.tar.gz"
tar -czf "$BUNDLE" -C "$TEMP_BASE" maven-repository
(cd "$DIST" && sha256sum "$(basename "$BUNDLE")" > "$(basename "$BUNDLE").sha256")
cat > "$DIST/manifest.txt" <<EOF
source=public_synthetic_pom_no_private_code
java_major=25
maven_version=3.10.2
spring_boot=4.2.0
spring_ai=2.1.0
junit_jupiter=6.1.3
mcp_sdk_version=2.2.0
flyway_version=13.13.0
checkstyle_version=14.5.0
coverage=jacoco_0.8.16
quality=checkstyle_3.6.0_pmd_3.28.0_spotbugs_4.10.5.0
offline_seed_verification=PASS
private_project_compilation=NOT_TESTED
postgresql_integration_tests=NOT_TESTED
EOF

# VERIFY_EXTRACTED_MAVEN_CACHE: no other project's cache, ~/.m2 or build workspace is trusted.
# Extract the ACTUAL outgoing archive and re-run all synthetic project gates
# against the exclusively extracted repository. A missing transitive/plugin
# dependency must fail the build before artifact publication.
VERIFY_DIR="$TEMP_BASE/verify"
mkdir "$VERIFY_DIR"
(cd "$DIST" && sha256sum -c "$(basename "$BUNDLE").sha256")
tar -xzf "$BUNDLE" -C "$VERIFY_DIR"
test -d "$VERIFY_DIR/maven-repository"
find "$VERIFY_DIR/maven-repository/org/apache/maven/plugins/maven-compiler-plugin" -type f -name 'maven-compiler-plugin-*.jar' -print -quit | grep -q .
(
  cd "$WORKSPACE"
  mvn -B -ntp -o "-Dmaven.repo.local=$VERIFY_DIR/maven-repository" -P"$P" "$DEPENDENCY:resolve" -DincludeScope=test
  mvn -B -ntp -o "-Dmaven.repo.local=$VERIFY_DIR/maven-repository" -P"$P" "$DEPENDENCY:resolve-plugins" "-DincludeArtifactIds=$PLUGINS"
  mvn -B -ntp -o "-Dmaven.repo.local=$VERIFY_DIR/maven-repository" -P"$P" clean verify
  mvn -B -ntp -o "-Dmaven.repo.local=$VERIFY_DIR/maven-repository" -P"$P" dependency:tree
  mvn -B -ntp -o "-Dmaven.repo.local=$VERIFY_DIR/maven-repository" -P"$P" checkstyle:checkstyle pmd:pmd pmd:cpd spotbugs:spotbugs
  mvn -B -ntp -o "-Dmaven.repo.local=$VERIFY_DIR/maven-repository" org.apache.maven.plugins:maven-help-plugin:3.6.0:describe -Dplugin=org.flywaydb:flyway-maven-plugin:13.13.0 -Dgoal=migrate -Ddetail=false
)

printf '%s\n' 'offline_extracted_bundle_verification=PASS' >> "$DIST/manifest.txt"
printf 'plugin_resolution=explicit_allowlist\ncache_jar_count=%s\ncache_file_bytes=%s\ncache_archive_bytes=%s\n' "$CACHE_JAR_COUNT" "$CACHE_FILE_BYTES" "$(stat -c %s "$BUNDLE")" >> "$DIST/manifest.txt"
printf '\nCreated %s\n' "$BUNDLE"
