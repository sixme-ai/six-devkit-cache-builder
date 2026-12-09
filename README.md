# Six DevKit — public Maven offline dependency builder

Public build-only repository. It contains public Maven coordinates, versions and synthetic tests, not private application source, POMs, credentials or internal repositories. Pocket ID and the DevKit toolchain remain independent of Maven dependency generation.

## Shared declarations and independent bundles

The canonical public declarations live in `bases/`: `common.json`, `security.json`, `ci-common.json` and the shared public Spring stack. CI Common supplies the toolchain and shared CI plugins, including those used by Common. Project-specific model templates live in `models/<project>/`; references select only the relevant declarations and historical versions. The composer rejects unknown references and cycles. It generates ordinary Maven POMs and scripts; Maven alone resolves dependency graphs, parents, BOMs, exclusions and plugins. No project workflow calls another project workflow or consumes another project's ZIP.

| Project | Model | Build script under `scripts/` | Artifact |
| --- | --- | --- | --- |
| Common | `common` | `build-six-common-cache.sh` | `six-common-maven-offline` |
| Security | `security` | `build-six-security-cache.sh` | `six-security-maven-offline` |
| CI Common | `ci-common` | `build-six-ci-common-cache.sh` | `six-ci-common-maven-offline` |
| CI Quality | `ci-quality` | `build-six-ci-quality-cache.sh` | `six-ci-common-quality-offline` |
| Aquifer | `aquifer` | `build-cache.sh` | `six-aquifer-maven-offline` |
| GitHub MCP | `github` | `build-six-github-cache.sh` | `six-github-maven-offline` |
| Chess | `chess` | `build-six-chess-cache.sh` | `six-chess-maven-offline` |
| Invoker | `agent-invoker` | `build-agent-invoker-cache.sh` | `agent-invoker-maven-offline` |

The Common public seed is based on the recorded source revision `5495f2bcbfe87aa32ae3444d002b5164930d5cb7`; it is not proof of a published private Common artifact. Compatibility models retain their existing version sets. To inspect generated declarations, run `python3 scripts/compose_models.py <project> <empty-directory>`. Edit templates and canonical bases, not generated files.

Each invocation builds in a new, empty Maven local repository. A separate read-through Central transport cache reuses verified immutable release artifacts across generations; it is not copied into the package. Missing artifacts are fetched from public Maven Central only, checked against the upstream SHA-1 and stored with a local SHA-256 integrity record. Metadata remains subject to upstream revalidation. Private and snapshot coordinates are rejected. Maven uses an isolated settings file with no credentials. Each finished repository is archived, extracted into a fresh directory and tested with Maven offline. The archive inventory records immutable artifacts; the manifest records source revision, selected model provenance, transport counts/bytes and generation time.

## Build and download

Use Java 25, Maven 3.10.2, Python 3 and the selected script above on Linux. Run `python3 -m unittest discover -s tests -v` with Maven on PATH for the composition and transport-cache tests. Run `bash scripts/build-maven-bundle.sh <project>` to generate the standalone bundle in `dist/`. Set `MAVEN_RESOLUTION_CACHE` to reuse a dedicated transport cache across local invocations (default `.build/central-cache`). A fresh cache is supported. Local generation needs access to Maven Central for misses and metadata.

Each Maven workflow calls the shared generation workflow with its project key. Changes to shared inputs trigger affected projects; changes to project-only inputs trigger that project. GitHub Actions restores a versioned transport-cache key and serializes generation on the same ref to avoid competing saves. Change the cache schema prefix to invalidate incompatible cache entries; individual corrupted entries are discarded and re-fetched. On the validation branch `agente/andreia`, or when `verify_reuse` is requested on dispatch, the workflow generates twice, compares the immutable inventories and verifies no repeated upstream artifact transfers. Metadata/checksum requests and the Actions cache download are separate costs; the reuse check does not assert zero network traffic.

Actions artifacts retain the existing tarball, SHA-256 and `manifest.txt` contract (7-day retention). Release assets keep their existing names and are published only from `main`; CI Quality remains artifact-only. Verify the SHA-256 before installation. No bundle contains the Maven executable or depends on another project's package. Repeated artifacts across independently usable bundles are intentional. A green synthetic build does not prove a private application build or installation into the DevKit; those require separate validation.

## Optional offline Pocket ID for agent terminals

The independent `Build Pocket ID portable offline runtime` Action downloads the **official Linux amd64 v2.19.1 binary** (pinned SHA-256), includes BSD-2-Clause license, a `localhost` launcher and OIDC/JWKS validation script, and publishes a public direct-download ZIP. No Docker, database server, toolchain or internet is needed **after this ZIP is transferred into the terminal**. The runner verifies real startup and localhost discovery/JWKS. Secrets and SQLite state are generated only in each local agent environment; never copy them into the public ZIP. Use an authorized transfer such as Google Drive to import the ZIP into an air-gapped agent terminal. Browser passkeys require a same-host browser on localhost or HTTPS; headless agents can provision a local confidential client and test real scoped JWT issuance plus invalid-secret denial via `./agent-m2m.sh provision` and `./agent-m2m.sh verify`. M2M is not Code+PKCE for a human user. This is an optional isolated test IdP, **not** the real remote QA stage.
