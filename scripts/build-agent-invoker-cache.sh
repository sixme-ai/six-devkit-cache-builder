#!/usr/bin/env bash
# Preserve the project-specific entry point; all resolution uses the shared generator.
set -Eeuo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
exec bash "$ROOT/scripts/build-maven-bundle.sh" agent-invoker
