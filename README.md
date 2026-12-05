# Six DevKit — public Maven offline dependency builder

Public build-only repository. The Maven workflows contain **public coordinates, versions and synthetic JUnit tests**; the separate Pocket ID workflow bundles its **public upstream open-source binary**. No private project checkout, application source, business rules, credentials, internal API schemas or project secrets.

## Independent GitHub Actions

| Project | Workflow (Actions → Run workflow) | Public manifest | Build script | Artifact |
| --- | --- | --- | --- | --- |
| Aquifer | `Build Aquifer Maven offline dependency bundle` | `pom.xml` | `scripts/build-cache.sh` | `six-aquifer-maven-offline` |
| GitHub MCP | `Build GitHub MCP Maven offline dependency bundle` | `pom-six-github.xml` | `scripts/build-six-github-cache.sh` | `six-github-maven-offline` |
| Chess | `Build Chess Maven offline dependency bundle` | `pom-six-chess.xml` | `scripts/build-six-chess-cache.sh` | `six-chess-maven-offline` |
| Security | `Build Six Security public Maven dependencies` | `pom-six-security.xml` | `scripts/build-six-security-cache.sh` | `six-security-maven-offline` |
| Invoker | `Build Agent Invoker public Maven offline dependencies` | `pom-agent-invoker.xml` | `scripts/build-agent-invoker-cache.sh` | `agent-invoker-maven-offline` |

**Self-sufficiency invariant:** every project's seed must include **its full own dependency and plugin graph, even if the same artifacts appear in the other bundles**. Repeated dependencies are deliberately shipped again in each ZIP; no cross-bundle deduplication or installation order is allowed. For Spring-based seeds, resolve project dependencies with `dependency:resolve` and resolve only explicitly allowlisted lifecycle, quality and project-specific plugins; never resolve every inherited managed plugin. Fail before packaging if an unrelated managed plugin JAR is present, log the largest JAR groups, and record artifact counts and bytes in the manifest. The build extracts the finished tarball into a fresh repository and re-executes Maven `-o` from that extracted repository. The baseline is the project's actual POM, not the dependencies of another project. A public synthetic seed verifies only its declared coordinates; private-project build tests remain a separate requirement.

Each workflow is **independent** and has its own `workflow_dispatch`, push-path filters, concurrency group, synthetic seed, Maven repository archive, SHA-256, manifest and artifact name. Updating one project's POM/script triggers **only its Action**. Updating the Aquifer workflow itself affects Aquifer only.

### Versions and scope

- Toolchain: Java 25 LTS; Maven 3.10.2 for every active Maven seed. The older Maven container is only a bootstrap image, never the resolver for the outgoing cache.
- Aquifer: Spring Boot 4.2.0 / Spring AI 2.1.0 / MCP SDK 2.2.0 / Flyway 13.13.0 / JUnit 6.1.3.
- GitHub MCP: Spring Boot 4.2.0, Spring AI 2.1.0, MCP SDK 2.2.0, Spring MVC/Tomcat, Spring AI MCP SDK + explicit servlet library, Spring Security, OAuth2 Resource Server and JOSE/JWT; JUnit 6.1.3, JaCoCo 0.8.16, Checkstyle, PMD, SpotBugs. **No automatic `spring-ai-starter-mcp-server-webmvc` transport**. No Chess/PostgreSQL seed dependencies.
- Security: Spring Boot 4.2.0, Spring AI 2.1.0, MCP Java SDK 2.2.0, JUnit 6.1.3, Commons Compress 1.28.0, Commons Codec 1.23.0, Commons Lang 3.22.0; Build Helper 3.8.0, Maven Compiler 3.16.0, Dependency 3.11.0, Install/Deploy 3.2.0, Surefire/Failsafe 3.6.1. The cache smoke test compiles a fixture source through Build Helper.
- Invoker: Jackson Databind 2.23.0, JUnit 6.1.3, Java 25 compiler 3.16.0, Surefire/Failsafe 3.6.1, Maven lifecycle and public quality plugins. Its synthetic seed verifies the extracted standalone cache; the private CI Common plugin is not included.
- Chess: all public dependencies from supported Chess POMs (sprint-3 and sprint-4): JUnit 6.1.3, Testcontainers PostgreSQL 2.0.5, PostgreSQL JDBC 42.7.14, Jackson Annotations 2.22 (test), compiler, resources 3.5.0, enforcer, Surefire/Failsafe. Artifacts repeated in other projects are still bundled independently here. **No Spring AI / OAuth / Aquifer dependencies** unless required by a Chess POM.

- CI Common: Maven API/Core 3.10.2, JUnit/Launcher 6.1.3, Compiler 3.16.0, Surefire/Failsafe 3.6.1, Dependency 3.11.0, Install 3.2.0, JaCoCo 0.8.16 and Checkstyle 14.5.0.

## Build and download

Select the **project-specific workflow** in the Actions tab, click **Run workflow** on `main`, then download **that workflow run's artifact**. A push modifying that project's manifest/script also starts its Action. Artifacts are retained for 7 days.

Each Maven dependency ZIP contains exactly one `maven-repository` tarball, its `.sha256`, and `manifest.txt`. The Maven executable distribution is separate; never include it in a dependency ZIP. Verify the SHA-256 before integrating into a local DevKit. No workflow checks out any private project or uploads secrets.

A green workflow proves only **public dependency resolution and synthetic online/offline smoke tests**. It does **not** prove that the real application builds, that OAuth authenticates, or that external provider/DB tests passed. Those must be run in the relevant private project and QA environment.

### Current dependency baseline

Active seeds target the current compatible version set only. No additional older Maven API, compiler or Surefire/Failsafe version is explicitly seeded for backward compatibility. Transitive dependencies required by upstream artifacts are preserved. `pom-six-github-compat.xml` is historical and is not built by any workflow.

## Optional offline Pocket ID for agent terminals

The independent `Build Pocket ID portable offline runtime` Action downloads the **official Linux amd64 v2.19.1 binary** (pinned SHA-256), includes BSD-2-Clause license, a `localhost` launcher and OIDC/JWKS validation script, and publishes a public direct-download ZIP. No Docker, database server, toolchain or internet is needed **after this ZIP is transferred into the terminal**. The runner verifies real startup and localhost discovery/JWKS. Secrets and SQLite state are generated only in each local agent environment; never copy them into the public ZIP. Use an authorized transfer such as Google Drive to import the ZIP into an air-gapped agent terminal. Browser passkeys require a same-host browser on localhost or HTTPS; headless agents can provision a local confidential client and test real scoped JWT issuance plus invalid-secret denial via `./agent-m2m.sh provision` and `./agent-m2m.sh verify`. M2M is not Code+PKCE for a human user. This is an optional isolated test IdP, **not** the real remote QA stage.
