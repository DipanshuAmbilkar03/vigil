#!/bin/sh
set -eu

# Seed the policy corpus on boot so `docker run` and managed platforms work
# without a separate setup command. Set VIGIL_SKIP_INGEST=1 when the corpus is
# managed externally or the vector store is pre-populated.
if [ "${VIGIL_SKIP_INGEST:-0}" != "1" ]; then
    vigil ingest data/policies --replace
fi

exec "$@"
