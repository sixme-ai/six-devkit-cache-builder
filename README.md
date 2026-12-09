# Six DevKit — public Maven offline dependency builder

Public build-only repository. It contains public Maven coordinates, versions and synthetic tests, not private application source, POMs, credentials or internal repositories. Pocket ID and the DevKit toolchain remain independent of Maven dependency generation.

## Shared declarations and independent bundles

`contracts/registry.json` is the only list of shared bases and their prerequisites. Common and Security inherit CI Common; CI Common has no shared prerequisite. Every non-base consumer inherits all registered bases. A new shared base requires a registry entry and its source exports, not changes to the consumer models or workflows. Any base can also provide a project-specific lifecycle probe; the existing probes support seed-only execution. The generator resolves the public projections and inherited probes in the same new Maven repository as the selected consumer. No workflow calls another project workflow or uses a previously generated ZIP.

The canonical shared inputs are **public-coordinate exports of pinned source revisions**, not a hand-maintained copy of the provider's version list. `source_contract.py` reads committed POMs and Maven overlay XML from an authorized local checkout, exporting only the public Maven declarations; `source_oracle.py` independently reads the committed inputs to export the expected declarations, source hashes and exact artifact coordinates. The public runner does not have private source credentials. `shared_contracts.py` rejects a projection that differs from the independent oracle, derives shared version aliases from the checked projection, and verifies the actual outgoing archive against the source oracle. Maven resolves managed versions, parents, imported BOMs, transitive dependencies and plugins; the source exporter does not implement dependency mediation. Declared profile variants are resolved separately, including the CI Common coverage/static overlays. Unrecognized coordinate-bearing source constructs fail closed. Existing historical and consumer-specific declarations remain in the template catalogue. The archive contains no private coordinates or synthetic build products.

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

## Refreshing shared source contracts

The registry identifies the exact source commit and status. CI Common is pinned to the source of the published 1.0.6 artifact. Common and Security are pinned development baselines, not published private artifacts. The independent export must be refreshed from the newly authorized source when a revision changes. On an authorized trusted machine, with the exact clean checkout available, set the registry commit and run:

```bash
python3 scripts/source_contract.py <base> <authorized-source-checkout>
python3 scripts/source_oracle.py <base> <authorized-source-checkout>
python3 scripts/shared_contracts.py check <consumer>
```

Both export paths read bytes from Git at the pinned revision, not edited working-tree files. All tracked `pom.xml` files and `config/maven/*.xml` are discovered automatically; other provider overlays must be listed in the registry. Only the generated public projection and public requirement receipt belong in this public repository. Review and verify their source correspondence on the trusted side before committing. The public runner can verify the pinned exports, not refresh or independently access a private repository. Provider code that introduces dependencies outside the supported Maven declarations needs an explicit public projection and independent source proof before it can be claimed covered. `contracts/catalog-bindings.json` maps legacy aliases to canonical public coordinates without version literals. Compatibility aliases and generator-only tools stay in `bases/`; a manually shadowed canonical alias is rejected. To inspect a consumer's generated declarations, run `python3 scripts/compose_models.py <project> <empty-directory>`.

Each invocation builds in a new, empty Maven local repository. A separate read-through Central transport cache reuses verified immutable release artifacts across generations; it is not copied into the package. Missing artifacts are fetched from public Maven Central only, checked against the upstream SHA-1 and stored with a local SHA-256 integrity record. Metadata remains subject to upstream revalidation. Private and snapshot coordinates are rejected. Maven uses an isolated settings file with no credentials. Each finished repository is archived and the consumer lifecycle is tested against an extraction. The separate source gate then checks required files in the actual archive and resolves the registered source models and inherited probes in a fresh extraction with the transport stopped and Maven offline. A missing exact version fails before upload. The archive inventory records immutable artifacts; the manifest records the independently checked source revisions, oracle hashes, selected model provenance, transport counts/bytes and generation time.

## Build and download

Use Java 25, Maven 3.10.2, Python 3 and the selected script above on Linux. Run `python3 -m unittest discover -s tests -v` with Maven on PATH for the composition and transport-cache tests. Run `bash scripts/build-maven-bundle.sh <project>` to generate the standalone bundle in `dist/`. Set `MAVEN_RESOLUTION_CACHE` to reuse a dedicated transport cache across local invocations (default `.build/central-cache`). A fresh cache is supported. Local generation needs access to Maven Central for misses and metadata.

Each Maven workflow calls the shared generation workflow with its project key. Changes to registered contracts or shared implementation trigger the existing workflows; consumers conservatively watch model changes so a future base probe needs no workflow edits. No new workflow is required for registration. GitHub Actions restores a versioned transport-cache key and serializes generation on the same ref to avoid competing saves. Change the cache schema prefix to invalidate incompatible cache entries; individual corrupted entries are discarded and re-fetched. On the validation branch `agente/andreia`, or when `verify_reuse` is requested on dispatch, the workflow generates twice, compares the immutable inventories and verifies no repeated upstream artifact transfers. Each generation also rejects repeated completed transfers of the same immutable artifact path. Metadata/checksum requests and the Actions cache download are separate costs; the reuse check does not assert zero network traffic.

Actions artifacts retain the existing tarball, SHA-256 and `manifest.txt` contract (7-day retention). Release assets keep their existing names and are published only from `main`; CI Quality remains artifact-only. Verify the SHA-256 before installation. No bundle contains the Maven executable or depends on another project's package. Repeated artifacts across independently usable bundles are intentional. A passing public source gate establishes the declared public requirements of the pinned shared sources and tested lifecycle probes, not a private application build, live private source freshness or installation into the DevKit; those require separate validation.

## Optional offline Pocket ID for agent terminals

The independent `Build Pocket ID portable offline runtime` Action downloads the **official Linux amd64 v2.19.1 binary** (pinned SHA-256), includes BSD-2-Clause license, a `localhost` launcher and OIDC/JWKS validation script, and publishes a public direct-download ZIP. No Docker, database server, toolchain or internet is needed **after this ZIP is transferred into the terminal**. The runner verifies real startup and localhost discovery/JWKS. Secrets and SQLite state are generated only in each local agent environment; never copy them into the public ZIP. Use an authorized transfer such as Google Drive to import the ZIP into an air-gapped agent terminal. Browser passkeys require a same-host browser on localhost or HTTPS; headless agents can provision a local confidential client and test real scoped JWT issuance plus invalid-secret denial via `./agent-m2m.sh provision` and `./agent-m2m.sh verify`. M2M is not Code+PKCE for a human user. This is an optional isolated test IdP, **not** the real remote QA stage.
