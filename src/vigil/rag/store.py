"""Vector storage backends.

Two implementations behind one protocol:

* `MemoryVectorStore` — numpy cosine + JSON persistence. Zero infrastructure,
  used by tests, CI and `make demo`.
* `PgVectorStore` — Postgres + pgvector with an HNSW index. The production path.

Both are also the index for the BM25 arm (`records()`), so hybrid retrieval
works identically on either backend.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import threading
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

import numpy as np

from vigil.schemas import ChunkRecord


@runtime_checkable
class VectorStore(Protocol):
    backend: str
    version: int

    def upsert(self, records: list[ChunkRecord], vectors: np.ndarray) -> None: ...
    def search(self, vector: np.ndarray, k: int) -> list[tuple[ChunkRecord, float]]: ...
    def records(self) -> list[ChunkRecord]: ...
    def clear(self) -> None: ...
    def __len__(self) -> int: ...


class MemoryVectorStore:
    backend = "memory"

    def __init__(self, path: Path | str | None = None) -> None:
        self._path = Path(path) if path else None
        self._lock = threading.Lock()
        self._records: dict[str, ChunkRecord] = {}
        self._vectors: dict[str, np.ndarray] = {}
        self.version = 0
        if self._path and self._path.exists():
            self._load()

    # -- persistence --------------------------------------------------------
    def _load(self) -> None:
        assert self._path is not None
        with contextlib.suppress(OSError):
            os.chmod(self._path, 0o600)
        payload = json.loads(self._path.read_text(encoding="utf-8"))
        for row in payload.get("chunks", []):
            record = ChunkRecord.model_validate(row["record"])
            self._records[record.chunk_id] = record
            self._vectors[record.chunk_id] = np.asarray(row["vector"], dtype=np.float32)
        self.version = int(payload.get("version", 1))

    def _persist(self) -> None:
        if self._path is None:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": self.version,
            "chunks": [
                {"record": record.model_dump(), "vector": self._vectors[key].tolist()}
                for key, record in self._records.items()
            ],
        }
        tmp = self._path.with_name(f".{self._path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle)
            os.chmod(tmp, 0o600)
            tmp.replace(self._path)
            with contextlib.suppress(OSError):
                os.chmod(self._path, 0o600)
        except BaseException:
            with contextlib.suppress(OSError):
                tmp.unlink()
            raise

    # -- protocol -----------------------------------------------------------
    def upsert(self, records: list[ChunkRecord], vectors: np.ndarray) -> None:
        if len(records) != len(vectors):
            raise ValueError("records and vectors must be aligned")
        with self._lock:
            for record, vector in zip(records, vectors, strict=True):
                self._records[record.chunk_id] = record
                self._vectors[record.chunk_id] = np.asarray(vector, dtype=np.float32)
            self.version += 1
            self._persist()

    def search(self, vector: np.ndarray, k: int) -> list[tuple[ChunkRecord, float]]:
        if not self._records or k <= 0:
            return []
        keys = list(self._records)
        matrix = np.vstack([self._vectors[key] for key in keys])
        scores = matrix @ np.asarray(vector, dtype=np.float32)
        order = np.argsort(-scores)[:k]
        return [(self._records[keys[i]], float(scores[i])) for i in order]

    def records(self) -> list[ChunkRecord]:
        return list(self._records.values())

    def clear(self) -> None:
        with self._lock:
            self._records.clear()
            self._vectors.clear()
            self.version += 1
            self._persist()

    def __len__(self) -> int:
        return len(self._records)


class PgVectorStore:
    backend = "pgvector"

    def __init__(self, dsn: str, dim: int) -> None:
        import psycopg

        self._dim = dim
        self._lock = threading.Lock()
        self.version = 0
        self._conn = psycopg.connect(_libpq_dsn(dsn), autocommit=True)
        self._bootstrap()

    def _bootstrap(self) -> None:
        with self._conn.cursor() as cur:
            cur.execute("CREATE EXTENSION IF NOT EXISTS vector")
            cur.execute(
                f"""
                CREATE TABLE IF NOT EXISTS chunks (
                    chunk_id          text PRIMARY KEY,
                    clause_id         text NOT NULL,
                    title             text NOT NULL,
                    body              text NOT NULL,
                    source            text NOT NULL,
                    section_path      text NOT NULL DEFAULT '',
                    document_title    text NOT NULL DEFAULT '',
                    document_owner    text NOT NULL DEFAULT '',
                    document_revision text NOT NULL DEFAULT '',
                    document_status   text NOT NULL DEFAULT '',
                    synthetic         boolean NOT NULL DEFAULT false,
                    embedding         vector({self._dim}) NOT NULL
                )
                """
            )
            # Additive migration for stores created before document metadata.
            for column, sql_type in (
                ("document_title", "text NOT NULL DEFAULT ''"),
                ("document_owner", "text NOT NULL DEFAULT ''"),
                ("document_revision", "text NOT NULL DEFAULT ''"),
                ("document_status", "text NOT NULL DEFAULT ''"),
                ("synthetic", "boolean NOT NULL DEFAULT false"),
            ):
                cur.execute(f"ALTER TABLE chunks ADD COLUMN IF NOT EXISTS {column} {sql_type}")
            cur.execute("CREATE INDEX IF NOT EXISTS chunks_clause_idx ON chunks (clause_id)")
            # Older pgvector builds lack HNSW; a sequential scan still works.
            with contextlib.suppress(Exception):
                cur.execute(
                    "CREATE INDEX IF NOT EXISTS chunks_embedding_idx "
                    "ON chunks USING hnsw (embedding vector_cosine_ops)"
                )

    @staticmethod
    def _literal(vector: np.ndarray) -> str:
        return "[" + ",".join(f"{float(x):.6f}" for x in vector) + "]"

    def upsert(self, records: list[ChunkRecord], vectors: np.ndarray) -> None:
        if len(records) != len(vectors):
            raise ValueError("records and vectors must be aligned")
        with self._lock, self._conn.cursor() as cur:
            for record, vector in zip(records, vectors, strict=True):
                cur.execute(
                    """
                    INSERT INTO chunks (
                        chunk_id, clause_id, title, body, source, section_path,
                        document_title, document_owner, document_revision, document_status,
                        synthetic, embedding
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::vector)
                    ON CONFLICT (chunk_id) DO UPDATE SET
                        clause_id = EXCLUDED.clause_id,
                        title = EXCLUDED.title,
                        body = EXCLUDED.body,
                        source = EXCLUDED.source,
                        section_path = EXCLUDED.section_path,
                        document_title = EXCLUDED.document_title,
                        document_owner = EXCLUDED.document_owner,
                        document_revision = EXCLUDED.document_revision,
                        document_status = EXCLUDED.document_status,
                        synthetic = EXCLUDED.synthetic,
                        embedding = EXCLUDED.embedding
                    """,
                    (
                        record.chunk_id,
                        record.clause_id,
                        record.title,
                        record.text,
                        record.source,
                        record.section_path,
                        record.document_title,
                        record.document_owner,
                        record.document_revision,
                        record.document_status,
                        record.synthetic,
                        self._literal(vector),
                    ),
                )
            self.version += 1

    def search(self, vector: np.ndarray, k: int) -> list[tuple[ChunkRecord, float]]:
        from psycopg.rows import dict_row

        with self._lock, self._conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT chunk_id, clause_id, title, body, source, section_path,
                       document_title, document_owner, document_revision, document_status,
                       synthetic,
                       1 - (embedding <=> %s::vector) AS score
                FROM chunks
                ORDER BY embedding <=> %s::vector
                LIMIT %s
                """,
                (self._literal(vector), self._literal(vector), k),
            )
            rows = cur.fetchall()
        return [(_row_to_record(row), float(row["score"])) for row in rows]

    def records(self) -> list[ChunkRecord]:
        from psycopg.rows import dict_row

        with self._lock, self._conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT chunk_id, clause_id, title, body, source, section_path,
                       document_title, document_owner, document_revision, document_status,
                       synthetic
                FROM chunks
                """
            )
            rows: list[dict[str, Any]] = cur.fetchall()
        return [_row_to_record(row) for row in rows]

    def clear(self) -> None:
        with self._lock, self._conn.cursor() as cur:
            cur.execute("TRUNCATE chunks")
            self.version += 1

    def __len__(self) -> int:
        with self._lock, self._conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM chunks")
            row = cur.fetchone()
        return int(row[0]) if row else 0


def _libpq_dsn(url: str) -> str:
    """Strip the SQLAlchemy driver suffix: `postgresql+psycopg://` -> `postgresql://`."""
    return re.sub(r"^(postgresql|postgres)\+\w+://", r"\1://", url)


def _row_to_record(row: dict[str, Any]) -> ChunkRecord:
    return ChunkRecord(
        chunk_id=row["chunk_id"],
        clause_id=row["clause_id"],
        title=row["title"],
        text=row["body"],
        source=row["source"],
        section_path=row.get("section_path", ""),
        document_title=row.get("document_title", ""),
        document_owner=row.get("document_owner", ""),
        document_revision=row.get("document_revision", ""),
        document_status=row.get("document_status", ""),
        synthetic=bool(row.get("synthetic", False)),
    )


def build_store(settings=None) -> VectorStore:
    from vigil.config import get_settings

    settings = settings or get_settings()
    if settings.vector_backend == "memory":
        return MemoryVectorStore(path=settings.memory_store_path)
    if settings.vector_backend == "pgvector":
        from vigil.db import effective_database_url

        return PgVectorStore(dsn=effective_database_url(settings), dim=settings.embedding_dim)
    raise RuntimeError(f"unknown vector backend: {settings.vector_backend}")


__all__ = ["MemoryVectorStore", "PgVectorStore", "VectorStore", "build_store"]
