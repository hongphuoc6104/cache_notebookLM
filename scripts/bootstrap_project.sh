#!/usr/bin/env bash
set -euo pipefail

# Bootstrap the current workspace with cache_notebookLM.
# Usage: ./scripts/bootstrap_project.sh [--project NAME] [--memory ID] [--docs ID] [...]
exec nblm-memory bootstrap "$@"
