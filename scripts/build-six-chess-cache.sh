#!/usr/bin/env bash
# Public dependency-only seed for chess. No checkout of private repositories.
set -Eeuo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TEMP_BASE="$(mktemp -d "${RUNNER_TEMP:-/tmp}/chess-cache-XXXXXXXX")"
trap 'rm -rf "$TEMP_BASE"' EXIT
REPOSITORY="$TEMP_BASE/maven-repository"
WORKSPACE="$TEMP_BASE/seed-chess"
DIST="$ROOT/dist"
mkdir -p "$REPOSITORY" "$WORKSPACE/src/main/java/dev/offline/cache" "$WORKSPACE/src/test/java/dev/offline/cache" "$DIST"
java -version 2>&1 | grep -Eq 'version "25([.+-]|")' || { echo 'JDK 25 required' >&2; exit 2; }
mvn -version | grep -Fq 'Apache Maven 3.10.2' || { echo 'Maven 3.10.2 required' >&2; exit 2; }
cp "$ROOT/pom-six-chess.xml" "$WORKSPACE/pom.xml"
cat > "$WORKSPACE/src/main/java/dev/offline/cache/Seed.java" <<'JAVA'
package dev.offline.cache;
public final class Seed {
  private Seed() { }
  public static int twice(int value) { return value * 2; }
}
JAVA
cat > "$WORKSPACE/src/test/java/dev/offline/cache/OfflineCacheTest.java" <<'JAVA'
package dev.offline.cache;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.assertEquals;
class OfflineCacheTest {
  @com.fasterxml.jackson.annotation.JsonProperty("public-seed")
  public String annotated() { return "public-seed"; }
  @Test void checksJUnit() { assertEquals(4, Seed.twice(2)); }
  @Test void checksJacksonAnnotations() throws NoSuchMethodException {
    assertEquals("public-seed", getClass().getMethod("annotated")
      .getAnnotation(com.fasterxml.jackson.annotation.JsonProperty.class).value());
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
PROFILES=""
echo "Resolving chess public dependencies and plugins..."
mvn_seed -U $PROFILES dependency:go-offline
mvn_seed $PROFILES dependency:resolve-plugins
mvn_seed $PROFILES clean verify
# No unrelated build quality plugins seeded for Chess.
echo "Verifying chess with Maven -o and the SAME repository..."
mvn_seed -o $PROFILES clean verify

test -s "$REPOSITORY/org/testcontainers/testcontainers-postgresql/2.0.5/testcontainers-postgresql-2.0.5.jar" || { echo "Missing org/testcontainers/testcontainers-postgresql/2.0.5/testcontainers-postgresql-2.0.5.jar" >&2; exit 3; }
test -s "$REPOSITORY/org/postgresql/postgresql/42.7.14/postgresql-42.7.14.jar" || { echo "Missing org/postgresql/postgresql/42.7.14/postgresql-42.7.14.jar" >&2; exit 3; }
test -s "$REPOSITORY/com/fasterxml/jackson/core/jackson-annotations/2.22/jackson-annotations-2.22.jar" || { echo "Missing Chess jackson-annotations:2.22" >&2; exit 3; }
test -s "$REPOSITORY/org/apache/maven/plugins/maven-resources-plugin/3.5.0/maven-resources-plugin-3.5.0.jar" || { echo "Missing Chess maven-resources-plugin:3.5.0" >&2; exit 3; }
find "$REPOSITORY" -name '*.lastUpdated' -type f -delete
BUNDLE="$DIST/six-chess-maven-repository-offline.tar.gz"
tar -czf "$BUNDLE" -C "$TEMP_BASE" maven-repository
(cd "$DIST" && sha256sum "$(basename "$BUNDLE")" > "$(basename "$BUNDLE").sha256")
cat > "$DIST/manifest.txt" <<EOF
source=public_synthetic_dependency_coordinates_only
project=chess
java_major=25
maven_version=3.10.2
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
  mvn -B -ntp -o "-Dmaven.repo.local=$VERIFY_DIR/maven-repository" $PROFILES clean verify
  mvn -B -ntp -o "-Dmaven.repo.local=$VERIFY_DIR/maven-repository" $PROFILES dependency:tree
  : # Chess has no Checkstyle, PMD or SpotBugs plugin in its own POM.
)

printf '%s\n' 'offline_extracted_bundle_verification=PASS' >> "$DIST/manifest.txt"
echo "Created $BUNDLE"
