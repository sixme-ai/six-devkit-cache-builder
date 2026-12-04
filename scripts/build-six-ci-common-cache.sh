#!/usr/bin/env bash
# Independent public-only Maven dependency seed for CI Common.
# Never checkout, read, or package a private repository.
set -Eeuo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BASE="$(mktemp -d)"
trap 'rm -rf "$BASE"' EXIT
REPOSITORY="$BASE/maven-repository"
WORKSPACE="$BASE/seed"
DIST="$ROOT/dist"
mkdir -p "$REPOSITORY" "$WORKSPACE/src/main/java/dev/offline/cache" \
  "$WORKSPACE/src/test/java/dev/offline/cache" "$DIST"

java -version 2>&1 | grep -Eq 'version "25([.+-]|")' || {
  echo 'Java 25 required' >&2
  exit 2
}
mvn -version | grep -Fq 'Apache Maven 3.10.2' || {
  echo 'Maven 3.10.2 required' >&2
  exit 2
}

cp "$ROOT/pom-six-ci-common.xml" "$WORKSPACE/pom.xml"
cat > "$WORKSPACE/src/main/java/dev/offline/cache/PublicApiProbe.java" <<'JAVA'
package dev.offline.cache;
import org.apache.maven.project.MavenProject;
import org.apache.maven.plugin.Mojo;
import com.google.gson.Gson;
import org.codehaus.plexus.util.StringUtils;
public final class PublicApiProbe {
  private PublicApiProbe() { }
  public static String coreName() { return MavenProject.class.getSimpleName(); }
  public static String pluginName() { return Mojo.class.getSimpleName(); }
  public static String json() { return new Gson().toJson(StringUtils.trim(" ok ")); }
}
JAVA
cat > "$WORKSPACE/src/test/java/dev/offline/cache/PublicApiProbeTest.java" <<'JAVA'
package dev.offline.cache;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.assertEquals;
class PublicApiProbeTest {
  @Test void loadsPublicMavenApis() {
    assertEquals("MavenProject", PublicApiProbe.coreName());
    assertEquals("Mojo", PublicApiProbe.pluginName());
    assertEquals("\"ok\"", PublicApiProbe.json());
    assertEquals("LauncherFactory", org.junit.platform.launcher.core.LauncherFactory.class.getSimpleName());
  }
}
JAVA
cat > "$WORKSPACE/src/test/java/dev/offline/cache/PublicApiProbeIT.java" <<'JAVA'
package dev.offline.cache;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.assertEquals;
class PublicApiProbeIT {
  @Test void integrationProbe() { assertEquals("\"ok\"", PublicApiProbe.json()); }
}
JAVA

cd "$WORKSPACE"
mvn_seed() { mvn -B -ntp "-Dmaven.repo.local=$REPOSITORY" "$@"; }
echo 'Resolve the complete public Maven 3.10.2/plugin graph'
mvn_seed -U org.apache.maven.plugins:maven-dependency-plugin:3.9.0:go-offline
mvn_seed org.apache.maven.plugins:maven-dependency-plugin:3.9.0:resolve-plugins
# Retain the previously supported public Maven API coordinates.
for dependency in org.apache.maven:maven-plugin-api:3.9.16 org.apache.maven:maven-core:3.9.16; do
  mvn_seed org.apache.maven.plugins:maven-dependency-plugin:3.9.0:get "-Dartifact=$dependency"
done
mvn_seed clean verify
# Retain exact plugin graphs required by older Security/CI Common consumers.
mvn_seed org.apache.maven.plugins:maven-surefire-plugin:3.5.6:test
mvn_seed org.apache.maven.plugins:maven-surefire-plugin:3.6.0:test
mvn_seed org.apache.maven.plugins:maven-surefire-plugin:3.6.1:test
mvn_seed org.apache.maven.plugins:maven-help-plugin:3.5.1:effective-pom -Doutput="$BASE/effective-pom.xml"
mvn_seed -o clean verify
mvn_seed -o org.apache.maven.plugins:maven-dependency-plugin:3.9.0:tree

for artifact in maven-plugin-api maven-core; do
  test -s "$REPOSITORY/org/apache/maven/$artifact/3.10.2/$artifact-3.10.2.jar" || {
    echo "Missing org.apache.maven:$artifact:3.10.2" >&2
    exit 3
  }
done
test -s "$REPOSITORY/org/apache/maven/maven/3.10.2/maven-3.10.2.pom" || {
  echo 'Missing org.apache.maven:maven:3.10.2 parent POM' >&2
  exit 3
}
while read -r artifact version; do
  test -s "$REPOSITORY/org/apache/maven/plugins/$artifact/$version/$artifact-$version.jar" || {
    echo "Missing Maven plugin $artifact:$version" >&2
    exit 3
  }
done <<'PLUGINS'
maven-compiler-plugin 3.15.0
maven-resources-plugin 3.5.0
maven-jar-plugin 3.5.1
maven-surefire-plugin 3.6.1
maven-install-plugin 3.1.4
maven-clean-plugin 3.5.0
maven-dependency-plugin 3.9.0
PLUGINS

while read -r group artifact version; do
  path="$REPOSITORY/${group//./\/}/$artifact/$version/$artifact-$version"
  test -s "$path.jar" && test -s "$path.pom" || {
    echo "Missing required public artifact $group:$artifact:$version" >&2
    exit 3
  }
done <<'ARTIFACTS'
org.junit.platform junit-platform-launcher 6.1.2
org.codehaus.plexus plexus-utils 3.6.0
com.google.code.gson gson 2.14.0
org.apache.maven.plugins maven-failsafe-plugin 3.5.6
org.apache.maven.plugins maven-help-plugin 3.5.1
org.apache.maven.plugins maven-checkstyle-plugin 3.6.0
org.apache.maven.plugins maven-pmd-plugin 3.28.0
org.jacoco jacoco-maven-plugin 0.8.15
com.puppycrawl.tools checkstyle 14.3.0
com.github.spotbugs spotbugs-maven-plugin 4.10.5.0
ARTIFACTS
# Never ship the private motor or its POM in this public repository.
test ! -e "$REPOSITORY/ai/sixme"
for version in 3.5.6 3.6.0 3.6.1; do
  jar="$REPOSITORY/org/apache/maven/plugins/maven-surefire-plugin/$version/maven-surefire-plugin-$version.jar"
  test -s "$jar" || exit 3
done
for artifact in maven-plugin-api maven-core; do
  test -s "$REPOSITORY/org/apache/maven/$artifact/3.9.16/$artifact-3.9.16.jar" || exit 3
done
find "$REPOSITORY" -type f -name '*.lastUpdated' -delete
BUNDLE="$DIST/six-ci-common-maven-repository-offline.tar.gz"
tar -czf "$BUNDLE" -C "$BASE" maven-repository
(cd "$DIST" && sha256sum "$(basename "$BUNDLE")" > "$(basename "$BUNDLE").sha256")

# Verify only the bytes that will be published, in a fresh isolated cache.
VERIFY_DIR="$BASE/verify-extracted"
mkdir -p "$VERIFY_DIR"
(cd "$DIST" && sha256sum -c "$(basename "$BUNDLE").sha256")
tar -xzf "$BUNDLE" -C "$VERIFY_DIR"
test -d "$VERIFY_DIR/maven-repository"
mvn -B -ntp -o "-Dmaven.repo.local=$VERIFY_DIR/maven-repository" clean verify
for report in \
  target/surefire-reports/TEST-dev.offline.cache.PublicApiProbeTest.xml \
  target/failsafe-reports/TEST-dev.offline.cache.PublicApiProbeIT.xml \
  target/site/jacoco/jacoco.xml; do
  test -s "$report"
done
mvn -B -ntp -o "-Dmaven.repo.local=$VERIFY_DIR/maven-repository" \
  org.apache.maven.plugins:maven-help-plugin:3.5.1:effective-pom -Doutput="$BASE/offline-effective-pom.xml"
mvn -B -ntp -o "-Dmaven.repo.local=$VERIFY_DIR/maven-repository" \
  org.apache.maven.plugins:maven-surefire-plugin:3.5.6:test
mvn -B -ntp -o "-Dmaven.repo.local=$VERIFY_DIR/maven-repository" \
  org.apache.maven.plugins:maven-surefire-plugin:3.6.0:test
mvn -B -ntp -o "-Dmaven.repo.local=$VERIFY_DIR/maven-repository" \
  org.apache.maven.plugins:maven-surefire-plugin:3.6.1:test
mvn -B -ntp -o "-Dmaven.repo.local=$VERIFY_DIR/maven-repository" \
  org.apache.maven.plugins:maven-dependency-plugin:3.9.0:tree

cp "$RUNNER_TEMP/apache-maven-3.10.2-bin.tar.gz" "$DIST/"
cp "$RUNNER_TEMP/apache-maven-3.10.2-bin.tar.gz.sha512" "$DIST/"
(cd "$DIST" && expected=$(awk '{print $1}' apache-maven-3.10.2-bin.tar.gz.sha512) && printf '%s  %s\n' "$expected" apache-maven-3.10.2-bin.tar.gz | sha512sum -c -)
cat > "$DIST/manifest.txt" <<'MANIFEST'
source=public_synthetic_dependency_coordinates_only
project=ci-common
java_major=25
maven_version=3.10.2
maven_core_version=3.10.2
maven_plugin_api_version=3.10.2
surefire_version=3.5.6
failsafe_version=3.5.6
public_ci_common_dependency_target=1.0.4
gson_version=2.14.0
junit_platform_launcher_version=6.1.2
plexus_utils_version=3.6.0
quality_plugins_verified_offline=PASS
private_motor_included=FALSE
surefire_compat_versions=3.5.6,3.6.0,3.6.1
synthetic_junit_execution=PASS
offline_extracted_bundle_verification=PASS
private_repository_checkout=FALSE
private_project_compilation=NOT_TESTED
external_integrations=NOT_TESTED
MANIFEST
echo "Verified public-only offline Maven cache: $BUNDLE"
