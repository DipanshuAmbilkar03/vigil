"""Deploy ClearCite as a Modal ASGI app.

Live deployment: https://dipanshuambilkar03--vigil-web.us-east.modal.run/app/

Usage:
    modal deploy deploy/modal/vigil_modal.py

The image downloads the fine-tuned YOLO weights from the GitHub release and
checks their SHA-256 at build time. A Modal Volume keeps the SQLite audit trail
and the policy index across cold starts. The `vigil-admin` Secret supplies the
administrator password and session signer, so only the operator can sign in to
add policies, save analyses, or record review decisions; visitors get read-only
browsing (image analysis requires sign-in). Rate-limit counters live in the
SQLite DB on the volume, so they are shared across containers.
The app has no LLM API key, so report prose uses the deterministic offline
responder; detection, retrieval, citation verification, severity rules, and the
review workflow all run for real.
"""

from __future__ import annotations

from pathlib import Path

import modal

_here = Path(__file__).resolve()
# Modal copies this entrypoint to /root in the container, so the repo-relative
# path only exists on the machine running `modal deploy`.
ROOT = _here.parents[2] if len(_here.parents) > 2 else Path("/root")

MODEL_RELEASE = "https://github.com/DipanshuAmbilkar03/vigil/releases/download/v1.3.0"
MODEL_SHA256 = "eb8a96f341b673a2af4740ab26fa31e4355e91907a91d69bc460d813cc86de57"
LABEL_MAP_SHA256 = "b86a7146242f53d9bade0441632a197d4c98fc165a4133fd20af1bf52743ecba"

APP_NAME = "vigil"
DATA_DIR = "/data"

_IGNORED_NAMES = {
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    "vigil.db",
    "vector_store.json",
}


def _ignore(path: Path) -> bool:
    """Keep caches and local audit data out of the deployed image."""
    return any(part in _IGNORED_NAMES for part in path.parts) or path.suffix in {
        ".pyc",
        ".pyo",
        ".sqlite3",
    }


app = modal.App(APP_NAME)

# One writer keeps the SQLite audit trail consistent. Modal commits volume
# changes in the background and once more when the container shuts down.
volume = modal.Volume.from_name("vigil-data", create_if_missing=True)

image = (
    modal.Image.debian_slim(python_version="3.12")
    .apt_install("libgomp1", "curl", "ca-certificates")
    .run_commands(
        "mkdir -p /root/models",
        f"curl -fsSL {MODEL_RELEASE}/vigil-ppe-yolo11s.pt -o /root/models/vigil-ppe-yolo11s.pt",
        f"echo '{MODEL_SHA256}  /root/models/vigil-ppe-yolo11s.pt' | sha256sum -c -",
        f"curl -fsSL {MODEL_RELEASE}/label_map.json -o /root/models/label_map.json",
        f"echo '{LABEL_MAP_SHA256}  /root/models/label_map.json' | sha256sum -c -",
    )
    .pip_install_from_requirements(
        str(ROOT / "deploy" / "modal" / "requirements.txt"),
        extra_index_url="https://download.pytorch.org/whl/cpu",
        extra_options="--no-deps",
    )
    .env(
        {
            "PYTHONPATH": "/root/src",
            "PYTHONUNBUFFERED": "1",
            "VIGIL_ENV": "prod",
            "VIGIL_DATABASE_URL": f"sqlite:///{DATA_DIR}/vigil.db",
            "VIGIL_MEMORY_STORE_PATH": f"{DATA_DIR}/vector_store.json",
            "VIGIL_YOLO_MODEL": "/root/models/vigil-ppe-yolo11s.pt",
            "VIGIL_YOLO_LABEL_MAP": "/root/models/label_map.json",
        }
    )
    .add_local_dir(str(ROOT / "src"), remote_path="/root/src", ignore=_ignore)
    .add_local_dir(str(ROOT / "data"), remote_path="/root/data", ignore=_ignore)
)


@app.function(
    image=image,
    volumes={DATA_DIR: volume},
    secrets=[modal.Secret.from_name("vigil-admin")],
    cpu=2,
    memory=2048,
    timeout=300,
    scaledown_window=120,
    max_containers=1,
)
@modal.concurrent(max_inputs=4)
@modal.asgi_app()
def web():
    import os
    import sys

    os.chdir("/root")
    sys.path.insert(0, "/root/src")

    from vigil.api.deps import build_services
    from vigil.api.main import create_app
    from vigil.config import Settings
    from vigil.rag.ingest import ingest_files

    settings = Settings()
    services = build_services(settings)

    # Seed bundled policies once per volume schema version. Append-ingest is
    # idempotent (chunk-id keyed upserts), so a marker bump adds any new
    # bundled documents (e.g. OSHA extracts) without wiping policies an
    # administrator added through the console.
    marker = Path(DATA_DIR) / ".policies-seeded-v2"
    if len(services.store) == 0 or not marker.exists():
        ingest_files(
            ["/root/data/policies"],
            services.store,
            services.embedder,
            replace=False,
        )
        services.retriever.invalidate()
        marker.write_text("v2\n", encoding="utf-8")

    return create_app(settings=settings, services=services)
