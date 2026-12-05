#!/usr/bin/env bash
# Public dependency-only seed for github-mcp. No checkout of private repositories.
set -Eeuo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TEMP_BASE="$(mktemp -d "${RUNNER_TEMP:-/tmp}/github-cache-XXXXXXXX")"
trap 'rm -rf "$TEMP_BASE"' EXIT
REPOSITORY="$TEMP_BASE/maven-repository"
WORKSPACE="$TEMP_BASE/seed-github-mcp"
DIST="$ROOT/dist"
mkdir -p "$REPOSITORY" "$WORKSPACE/src/main/java/dev/offline/cache" "$WORKSPACE/src/test/java/dev/offline/cache" "$DIST"
java -version 2>&1 | grep -Eq 'version "25([.+-]|")' || { echo 'JDK 25 required' >&2; exit 2; }
MAVEN_VERSION=3.10.2
MAVEN_ARCHIVE="$TEMP_BASE/apache-maven-$MAVEN_VERSION-bin.tar.gz"
MAVEN_SHA256=8ba13121794243e604dbca50439f6ae649ce602675a167129556fd502947b249
# The existing public runner starts with Maven 3.9.16. Verify the canonical
# distribution before running any dependency resolution under Maven 3.10.2.
if [[ "$(mvn -version)" != *"Apache Maven $MAVEN_VERSION"* ]]; then
  curl -fsSL --retry 3 --connect-timeout 15 --max-time 180 \
    "https://dlcdn.apache.org/maven/maven-3/$MAVEN_VERSION/binaries/apache-maven-$MAVEN_VERSION-bin.tar.gz" \
    -o "$MAVEN_ARCHIVE"
  printf '%s  %s\n' "$MAVEN_SHA256" "$MAVEN_ARCHIVE" | sha256sum -c -
  tar -xzf "$MAVEN_ARCHIVE" -C "$TEMP_BASE"
  export PATH="$TEMP_BASE/apache-maven-$MAVEN_VERSION/bin:$PATH"
fi
[[ "$(mvn -version)" == *"Apache Maven $MAVEN_VERSION"* ]] || { echo 'Maven 3.10.2 required' >&2; exit 2; }
cp "$ROOT/pom-six-github.xml" "$WORKSPACE/pom.xml"
cat > "$WORKSPACE/src/main/java/dev/offline/cache/Seed.java" <<'JAVA'
package dev.offline.cache;
public final class Seed {
  private Seed() { }
  public static int twice(int value) { return value * 2; }
  public static void main(String[] args) { System.out.println(twice(2)); }
}
JAVA
cat > "$WORKSPACE/src/test/java/dev/offline/cache/OfflineCacheTest.java" <<'JAVA'
package dev.offline.cache;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.assertEquals;
class OfflineCacheTest {
  @Test void checksJUnit() { assertEquals(4, Seed.twice(2)); }
}
JAVA
# Verify the exact SDK 2.2.0 Servlet sweeper API at compile and test time.
cat > "$WORKSPACE/src/test/java/dev/offline/cache/McpSweepApiTest.java" <<'JAVA'
package dev.offline.cache;
import io.modelcontextprotocol.server.transport.HttpServletStreamableServerTransportProvider;
import java.time.Duration;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.assertNotNull;
class McpSweepApiTest {
  @Test void exposesSdkSessionSweeper() {
    assertNotNull(HttpServletStreamableServerTransportProvider.builder()
        .sessionSweepInterval(Duration.ofSeconds(3)));
  }
}
JAVA
cat > "$WORKSPACE/src/test/java/dev/offline/cache/CommonsDependencyTest.java" <<'JAVA'
package dev.offline.cache;
import org.apache.commons.compress.archivers.zip.ZipArchiveEntry;
import org.apache.commons.codec.binary.Hex;
import org.apache.commons.lang3.StringUtils;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.assertEquals;
class CommonsDependencyTest {
  @Test void exercisesPinnedLibraries() {
    assertEquals("sample", new ZipArchiveEntry("sample").getName());
    assertEquals("2a", Hex.encodeHexString(new byte[] {42}));
    assertEquals("sample", StringUtils.trim(" sample "));
  }
}
JAVA
cat > "$WORKSPACE/src/test/java/dev/offline/cache/OfflineCacheIT.java" <<'JAVA'
package dev.offline.cache;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.assertEquals;
class OfflineCacheIT {
  @Test void checksFailsafe() { assertEquals(6, Seed.twice(3)); }
}
JAVA
cd "$WORKSPACE"
mvn_seed() { mvn -B -ntp "-Dmaven.repo.local=$REPOSITORY" "$@"; }
PROFILES="-Pci-coverage,offline-quality"
echo "Resolving github-mcp public dependencies and plugins..."
# Resolve all project scopes, but never the parent's entire pluginManagement.
DEPENDENCY=org.apache.maven.plugins:maven-dependency-plugin:3.11.0
PLUGINS=maven-clean-plugin,maven-resources-plugin,maven-compiler-plugin,maven-surefire-plugin,maven-jar-plugin,maven-failsafe-plugin,maven-install-plugin,maven-deploy-plugin,maven-dependency-plugin,jacoco-maven-plugin,maven-checkstyle-plugin,maven-pmd-plugin,spotbugs-maven-plugin,spring-boot-maven-plugin
mvn_seed -U $PROFILES "$DEPENDENCY:resolve" -DincludeScope=test
mvn_seed $PROFILES "$DEPENDENCY:resolve-plugins" "-DincludeArtifactIds=$PLUGINS"
mvn_seed $PROFILES clean install
mvn_seed $PROFILES checkstyle:checkstyle pmd:pmd pmd:cpd spotbugs:spotbugs
echo "Verifying github-mcp with Maven -o and the SAME repository..."
mvn_seed -o $PROFILES clean verify
mvn_seed -o $PROFILES checkstyle:checkstyle pmd:pmd pmd:cpd spotbugs:spotbugs
for artifact in mcp mcp-core mcp-json-jackson3; do
  test -s "$REPOSITORY/io/modelcontextprotocol/sdk/$artifact/2.2.0/$artifact-2.2.0.jar" || { echo "Missing canonical SDK $artifact:2.2.0" >&2; exit 3; }
done
test -s "$REPOSITORY/io/modelcontextprotocol/sdk/mcp-bom/2.2.0/mcp-bom-2.2.0.pom" || { echo 'Missing canonical SDK mcp-bom:2.2.0' >&2; exit 3; }
test -s "$REPOSITORY/org/springframework/ai/spring-ai-mcp/2.1.0/spring-ai-mcp-2.1.0.jar" || { echo "Missing org/springframework/ai/spring-ai-mcp/2.1.0/spring-ai-mcp-2.1.0.jar" >&2; exit 3; }
test -s "$REPOSITORY/org/springframework/ai/mcp-spring-webmvc/2.1.0/mcp-spring-webmvc-2.1.0.jar" || { echo "Missing org/springframework/ai/mcp-spring-webmvc/2.1.0/mcp-spring-webmvc-2.1.0.jar" >&2; exit 3; }
test -s "$REPOSITORY/org/springframework/boot/spring-boot-starter-security/4.2.0/spring-boot-starter-security-4.2.0.jar" || { echo "Missing org/springframework/boot/spring-boot-starter-security/4.2.0/spring-boot-starter-security-4.2.0.jar" >&2; exit 3; }
test -s "$REPOSITORY/org/springframework/boot/spring-boot-starter-oauth2-resource-server/4.2.0/spring-boot-starter-oauth2-resource-server-4.2.0.jar" || { echo "Missing org/springframework/boot/spring-boot-starter-oauth2-resource-server/4.2.0/spring-boot-starter-oauth2-resource-server-4.2.0.jar" >&2; exit 3; }
test -s "$REPOSITORY/org/springframework/security/spring-security-oauth2-jose/7.2.0/spring-security-oauth2-jose-7.2.0.jar" || { echo "Missing org/springframework/security/spring-security-oauth2-jose/7.2.0/spring-security-oauth2-jose-7.2.0.jar" >&2; exit 3; }
for gav in \
  org/apache/commons/commons-compress/1.28.0/commons-compress-1.28.0 \
  commons-codec/commons-codec/1.23.0/commons-codec-1.23.0 \
  org/apache/commons/commons-lang3/3.22.0/commons-lang3-3.22.0; do
  test -s "$REPOSITORY/$gav.jar" && test -s "$REPOSITORY/$gav.pom" || {
    echo "Missing exact public GAV: $gav" >&2; exit 3;
  }
done
# The seed is not a dependency of the real project.
rm -rf "$REPOSITORY/dev/offline/cache"
test ! -e "$REPOSITORY/ai/sixme" || { echo 'Unexpected private artifacts' >&2; exit 3; }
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
BUNDLE="$DIST/six-github-maven-repository-offline.tar.gz"
tar -czf "$BUNDLE" -C "$TEMP_BASE" maven-repository
(cd "$DIST" && sha256sum "$(basename "$BUNDLE")" > "$(basename "$BUNDLE").sha256")
cat > "$DIST/manifest.txt" <<EOF
source=public_synthetic_dependency_coordinates_only
project=github-mcp
java_major=25
maven_version=3.10.2
spring_boot_version=4.2.0
spring_ai_version=2.1.0
junit_jupiter_version=6.1.3
commons_compress_version=1.28.0
commons_codec_version=1.23.0
commons_lang3_version=3.22.0
maven_surefire_version=3.6.1
mcp_sdk_version=2.2.0
jacoco_version=0.8.16
checkstyle_version=14.5.0
maven_dependency_plugin_version=3.11.0
offline_seed_verification=PASS
private_project_compilation=NOT_TESTED
external_integrations=NOT_TESTED
no_private_source_or_business_logic=TRUE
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
  mvn -B -ntp -o "-Dmaven.repo.local=$VERIFY_DIR/maven-repository" $PROFILES "$DEPENDENCY:resolve" -DincludeScope=test
  mvn -B -ntp -o "-Dmaven.repo.local=$VERIFY_DIR/maven-repository" $PROFILES "$DEPENDENCY:resolve-plugins" "-DincludeArtifactIds=$PLUGINS"
  mvn -B -ntp -o "-Dmaven.repo.local=$VERIFY_DIR/maven-repository" $PROFILES clean install
  for report in OfflineCacheTest McpSweepApiTest CommonsDependencyTest; do
    test -s "target/surefire-reports/TEST-dev.offline.cache.$report.xml"
  done
  test -s target/failsafe-reports/TEST-dev.offline.cache.OfflineCacheIT.xml
  test "$(java -jar target/github-mcp-cache-seed-1.0.0.jar)" = 4
  mvn -B -ntp -o "-Dmaven.repo.local=$VERIFY_DIR/maven-repository" $PROFILES dependency:tree
  mvn -B -ntp -o "-Dmaven.repo.local=$VERIFY_DIR/maven-repository" $PROFILES checkstyle:checkstyle pmd:pmd pmd:cpd spotbugs:spotbugs
)

printf '%s\n' 'offline_extracted_bundle_verification=PASS' >> "$DIST/manifest.txt"
printf 'plugin_resolution=explicit_allowlist\ncache_jar_count=%s\ncache_file_bytes=%s\ncache_archive_bytes=%s\n' "$CACHE_JAR_COUNT" "$CACHE_FILE_BYTES" "$(stat -c %s "$BUNDLE")" >> "$DIST/manifest.txt"
echo "Created $BUNDLE"
