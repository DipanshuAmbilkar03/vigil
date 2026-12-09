#!/usr/bin/env python3
"""Publish this checkout as a Hugging Face Docker Space.

Usage:
    HF_TOKEN=hf_... uv run --with huggingface_hub python scripts/deploy_hf_space.py

The Space builds the repository Dockerfile, which downloads the fine-tuned
weights from the GitHub release. No model files are uploaded.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Keep the Space small: code, policies, tests used by the build, and the Docker
# entrypoint. Weights, training data, and local databases are excluded.
COPY_FILES = (
    "Dockerfile",
    "LICENSE",
    "pyproject.toml",
    "uv.lock",
    "docker-entrypoint.sh",
    ".dockerignore",
)
COPY_DIRS = ("src", "data", "evals")
IGNORE = shutil.ignore_patterns(
    "__pycache__",
    "*.py[cod]",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    "vector_store.json",
    "vigil.db",
    "*.sqlite3",
)


def stage(destination: Path) -> None:
    for name in COPY_FILES:
        source = ROOT / name
        if not source.exists():
            raise FileNotFoundError(f"missing deploy file: {source}")
        shutil.copy2(source, destination / name)

    for name in COPY_DIRS:
        source = ROOT / name
        if not source.exists():
            raise FileNotFoundError(f"missing deploy directory: {source}")
        shutil.copytree(source, destination / name, ignore=IGNORE)

    readme = ROOT / "deploy" / "huggingface" / "README.md"
    shutil.copy2(readme, destination / "README.md")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--repo-id",
        help="Hugging Face Space id, e.g. username/vigil. Defaults to <username>/vigil.",
    )
    parser.add_argument(
        "--token",
        default=os.environ.get("HF_TOKEN"),
        help="Hugging Face write token. Defaults to $HF_TOKEN.",
    )
    parser.add_argument("--private", action="store_true", help="Create a private Space.")
    args = parser.parse_args()

    if not args.token:
        print("Set HF_TOKEN (or pass --token) with a Hugging Face write token.", file=sys.stderr)
        return 2

    try:
        from huggingface_hub import HfApi
    except ImportError:
        print(
            "huggingface_hub is not installed. Run with:\n"
            "  uv run --with huggingface_hub python scripts/deploy_hf_space.py",
            file=sys.stderr,
        )
        return 2

    api = HfApi(token=args.token)
    username = api.whoami()["name"]
    repo_id = args.repo_id or f"{username}/vigil"

    with tempfile.TemporaryDirectory(prefix="vigil-space-") as tmp:
        staging = Path(tmp)
        stage(staging)
        api.create_repo(
            repo_id=repo_id,
            repo_type="space",
            space_sdk="docker",
            exist_ok=True,
            private=args.private,
        )
        api.upload_folder(
            folder_path=str(staging),
            repo_id=repo_id,
            repo_type="space",
            commit_message="Deploy Vigil safety console",
        )

    print(f"Space: https://huggingface.co/spaces/{repo_id}")
    print("Builds appear under the Space's 'Logs' tab.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
