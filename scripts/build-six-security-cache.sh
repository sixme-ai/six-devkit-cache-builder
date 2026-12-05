#!/usr/bin/env bash
# Public dependencies only. Six Security source and CI Common plugin are never fetched.
set -Eeuo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BASE="$(mktemp -d)"
trap 'rm -rf "$BASE"' EXIT
REPOSITORY="$BASE/maven-repository"
SEED="$BASE/seed"
DIST="$ROOT/dist"
mkdir -p "$REPOSITORY" "$SEED/src/main/java/dev/offline/cache" "$SEED/src/test/java/dev/offline/cache" "$SEED/src/test-fixtures/java/dev/offline/cache" "$DIST"
java -version 2>&1 | grep -Eq 'version "25([.+-]|")' || { echo "Java 25 required" >&2; exit 2; }
mvn -version | grep -Fq 'Apache Maven 3.10.2' || { echo "Maven 3.10.2 required" >&2; exit 2; }
cp "$ROOT/pom-six-security.xml" "$SEED/pom.xml"
cat > "$SEED/src/main/java/dev/offline/cache/SecurityApiProbe.java" <<'JAVA'
package dev.offline.cache;
import org.springframework.security.oauth2.client.registration.ClientRegistration;
import org.apache.commons.compress.archivers.zip.ZipArchiveEntry;
public final class SecurityApiProbe {
  private SecurityApiProbe() { }
  public static String supportedTypes() {
    return ClientRegistration.class.getSimpleName() + ":" + ZipArchiveEntry.class.getSimpleName();
  }
}
JAVA
cat > "$SEED/src/test-fixtures/java/dev/offline/cache/FixtureMarker.java" <<'JAVA'
package dev.offline.cache;
public final class FixtureMarker {
  private FixtureMarker() { }
  public static String value() { return "build-helper-3.8.0"; }
}
JAVA
cat > "$SEED/src/test/java/dev/offline/cache/SecurityApiProbeTest.java" <<'JAVA'
package dev.offline.cache;
import io.modelcontextprotocol.server.transport.HttpServletStreamableServerTransportProvider;
import java.time.Duration;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
class SecurityApiProbeTest {
  @Test void resolvesOAuthClientAndSafeZipLibraries() {
    assertEquals("ClientRegistration:ZipArchiveEntry", SecurityApiProbe.supportedTypes());
    assertEquals("build-helper-3.8.0", FixtureMarker.value());
    assertNotNull(HttpServletStreamableServerTransportProvider.builder()
        .sessionSweepInterval(Duration.ofSeconds(3)));
  }
}
JAVA
cat > "$SEED/src/test/java/dev/offline/cache/SecurityApiProbeIT.java" <<'JAVA'
package dev.offline.cache;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.assertEquals;
class SecurityApiProbeIT {
  @Test void resolvesClientRegistrationInIntegrationPhase() {
    assertEquals("ClientRegistration:ZipArchiveEntry", SecurityApiProbe.supportedTypes());
  }
}
JAVA
cd "$SEED"
mvn_seed() { mvn -B -ntp "-Dmaven.repo.local=$REPOSITORY" "$@"; }
# Resolve all project scopes, but never the parent's entire pluginManagement.
DEPENDENCY=org.apache.maven.plugins:maven-dependency-plugin:3.11.0
PLUGINS=maven-clean-plugin,maven-resources-plugin,maven-compiler-plugin,maven-surefire-plugin,maven-jar-plugin,maven-failsafe-plugin,maven-install-plugin,maven-deploy-plugin,maven-dependency-plugin,jacoco-maven-plugin,maven-checkstyle-plugin,maven-pmd-plugin,spotbugs-maven-plugin,build-helper-maven-plugin
mvn_seed -U "$DEPENDENCY:resolve" -DincludeScope=test
mvn_seed "$DEPENDENCY:resolve-plugins" "-DincludeArtifactIds=$PLUGINS"
mvn_seed clean verify
mvn_seed checkstyle:checkstyle pmd:pmd pmd:cpd spotbugs:spotbugs
mvn_seed install -DskipTests
test -s "$SEED/target/surefire-reports/TEST-dev.offline.cache.SecurityApiProbeTest.xml"
test -s "$SEED/target/failsafe-reports/TEST-dev.offline.cache.SecurityApiProbeIT.xml"
test -s "$SEED/target/site/jacoco/jacoco.xml"
for spec in \
  org/springframework/boot/spring-boot-starter-oauth2-client/4.2.0/spring-boot-starter-oauth2-client-4.2.0.jar \
  org/springframework/ai/spring-ai-mcp/2.1.0/spring-ai-mcp-2.1.0.jar \
  io/modelcontextprotocol/sdk/mcp/2.2.0/mcp-2.2.0.jar \
  org/apache/commons/commons-compress/1.28.0/commons-compress-1.28.0.jar \
  commons-codec/commons-codec/1.23.0/commons-codec-1.23.0.jar \
  org/apache/commons/commons-lang3/3.22.0/commons-lang3-3.22.0.jar \
  org/codehaus/mojo/build-helper-maven-plugin/3.8.0/build-helper-maven-plugin-3.8.0.jar \
  org/apache/maven/plugins/maven-compiler-plugin/3.16.0/maven-compiler-plugin-3.16.0.jar \
  org/apache/maven/plugins/maven-dependency-plugin/3.11.0/maven-dependency-plugin-3.11.0.jar \
  org/apache/maven/plugins/maven-resources-plugin/3.5.0/maven-resources-plugin-3.5.0.jar \
  org/apache/maven/plugins/maven-jar-plugin/3.5.1/maven-jar-plugin-3.5.1.jar \
  org/apache/maven/plugins/maven-surefire-plugin/3.6.1/maven-surefire-plugin-3.6.1.jar \
  org/apache/maven/plugins/maven-failsafe-plugin/3.6.1/maven-failsafe-plugin-3.6.1.jar \
  org/apache/maven/plugins/maven-install-plugin/3.2.0/maven-install-plugin-3.2.0.jar \
  org/apache/maven/plugins/maven-deploy-plugin/3.2.0/maven-deploy-plugin-3.2.0.jar; do
  test -s "$REPOSITORY/$spec" || { echo "Missing public coordinate: $spec" >&2; exit 3; }
done
rm -rf "$REPOSITORY/dev/offline/cache"
test ! -e "$REPOSITORY/ai/sixme" || { echo "Unexpected private artifacts" >&2; exit 3; }
find "$REPOSITORY" -name '*.lastUpdated' -type f -delete
# These managed plugins are not used by this seed. Reject pollution rather than pruning transitive dependencies.
for artifact in kotlin-maven-plugin hibernate-maven-plugin liquibase-maven-plugin jooq-codegen-maven native-maven-plugin protobuf-maven-plugin flyway-maven-plugin; do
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
BUNDLE="$DIST/six-security-maven-repository-offline.tar.gz"
tar -czf "$BUNDLE" -C "$BASE" maven-repository
(cd "$DIST" && sha256sum six-security-maven-repository-offline.tar.gz > six-security-maven-repository-offline.tar.gz.sha256)
mkdir -p "$BASE/fresh"
(cd "$DIST" && sha256sum -c six-security-maven-repository-offline.tar.gz.sha256)
tar -xzf "$DIST/six-security-maven-repository-offline.tar.gz" -C "$BASE/fresh"
mvn -B -ntp -o "-Dmaven.repo.local=$BASE/fresh/maven-repository" "$DEPENDENCY:resolve" -DincludeScope=test
mvn -B -ntp -o "-Dmaven.repo.local=$BASE/fresh/maven-repository" "$DEPENDENCY:resolve-plugins" "-DincludeArtifactIds=$PLUGINS"
mvn -B -ntp -o "-Dmaven.repo.local=$BASE/fresh/maven-repository" clean verify
mvn -B -ntp -o "-Dmaven.repo.local=$BASE/fresh/maven-repository" checkstyle:checkstyle pmd:pmd pmd:cpd spotbugs:spotbugs
mvn -B -ntp -o "-Dmaven.repo.local=$BASE/fresh/maven-repository" install -DskipTests
test -s "$SEED/target/surefire-reports/TEST-dev.offline.cache.SecurityApiProbeTest.xml"
test -s "$SEED/target/failsafe-reports/TEST-dev.offline.cache.SecurityApiProbeIT.xml"
test -s "$SEED/target/site/jacoco/jacoco.xml"
cat > "$DIST/manifest.txt" <<'MANIFEST'
source=public_synthetic_dependency_coordinates_only
project=six-security
java_major=25
maven_version=3.10.2
spring_boot_version=4.2.0
spring_ai_version=2.1.0
mcp_sdk_version=2.2.0
junit_jupiter_version=6.1.3
build_helper_maven_plugin_version=3.8.0
maven_compiler_plugin_version=3.16.0
maven_dependency_plugin_version=3.11.0
maven_surefire_version=3.6.1
maven_failsafe_version=3.6.1
jacoco_version=0.8.16
checkstyle_version=14.5.0
quality_plugins_verified_offline=PASS
offline_extracted_bundle_verification=PASS
private_ci_common_plugin=NOT_INCLUDED
private_security_project_build=NOT_TESTED
external_integrations=NOT_TESTED
MANIFEST
printf 'plugin_resolution=explicit_allowlist\ncache_jar_count=%s\ncache_file_bytes=%s\ncache_archive_bytes=%s\n' "$CACHE_JAR_COUNT" "$CACHE_FILE_BYTES" "$(stat -c %s "$BUNDLE")" >> "$DIST/manifest.txt"
echo "Public Six Security Maven cache verified"
