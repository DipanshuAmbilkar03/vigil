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
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        tmp.replace(self._path)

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
                    chunk_id     text PRIMARY KEY,
                    clause_id    text NOT NULL,
                    title        text NOT NULL,
                    body         text NOT NULL,
                    source       text NOT NULL,
                    section_path text NOT NULL DEFAULT '',
                    embedding    vector({self._dim}) NOT NULL
                )
                """
            )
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
                        chunk_id, clause_id, title, body, source, section_path, embedding
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s::vector)
                    ON CONFLICT (chunk_id) DO UPDATE SET
                        clause_id = EXCLUDED.clause_id,
                        title = EXCLUDED.title,
                        body = EXCLUDED.body,
                        source = EXCLUDED.source,
                        section_path = EXCLUDED.section_path,
                        embedding = EXCLUDED.embedding
                    """,
                    (
                        record.chunk_id,
                        record.clause_id,
                        record.title,
                        record.text,
                        record.source,
                        record.section_path,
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
            cur.execute("SELECT chunk_id, clause_id, title, body, source, section_path FROM chunks")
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
    )


def build_store(settings=None) -> VectorStore:
    from vigil.config import get_settings

    settings = settings or get_settings()
    if settings.vector_backend == "memory":
        return MemoryVectorStore(path=settings.memory_store_path)
    if settings.vector_backend == "pgvector":
        return PgVectorStore(dsn=settings.database_url, dim=settings.embedding_dim)
    raise RuntimeError(f"unknown vector backend: {settings.vector_backend}")


__all__ = ["MemoryVectorStore", "PgVectorStore", "VectorStore", "build_store"]
