from __future__ import annotations

import pytest

from memory.vector_memory import XHSVectorMemory


class FakeCollection:
    def __init__(self):
        self.upsert_calls = []
        self.query_calls = []

    def upsert(self, **kwargs):
        self.upsert_calls.append(kwargs)

    def query(self, **kwargs):
        self.query_calls.append(kwargs)
        return {
            "ids": [["content-1"]],
            "documents": [["semantic doc"]],
            "metadatas": [[{"domain": "wellness", "subdomain": "sleep"}]],
            "distances": [[0.25]],
        }

    def delete(self, **kwargs):
        return None

    def count(self):
        return 1


def test_upsert_preserves_existing_xhs_contents_inputs_and_scalar_metadata(monkeypatch, tmp_path):
    collection = FakeCollection()
    client = FakeClient(collection)

    monkeypatch.setattr("memory.vector_memory.chromadb.PersistentClient", lambda path: client)
    monkeypatch.setattr("memory.vector_memory.embed_texts", lambda texts: [[0.1, 0.2] for _ in texts])

    memory = XHSVectorMemory(persist_dir=tmp_path / "chroma")
    memory.upsert_content(
        content_id="content-v4",
        embedding_text="防晒 通勤 上班族",
        metadata={
            "content_id": "content-v4",
            "status": "reviewed",
            "topic": "防晒",
            "angle": "通勤",
            "title": "防晒三步",
            "target_group": "上班族",
            "created_at": "2026-09-08T12:00:00+08:00",
            "published_at": "",
            "performance_level": "unknown",
            "domain": "beauty",
            "subdomain": "skincare",
            "content_intent": "how_to",
            "profile_version": "beauty-v1",
            "risk_level": "low",
        },
    )

    assert client.collection_kwargs == {
        "name": "xhs_contents",
        "metadata": {"description": "XHS content semantic memory"},
    }
    assert collection.upsert_calls == [
        {
            "ids": ["content-v4"],
            "documents": ["防晒 通勤 上班族"],
            "embeddings": [[0.1, 0.2]],
            "metadatas": [
                {
                    "content_id": "content-v4",
                    "status": "reviewed",
                    "topic": "防晒",
                    "angle": "通勤",
                    "title": "防晒三步",
                    "target_group": "上班族",
                    "created_at": "2026-09-08T12:00:00+08:00",
                    "published_at": "",
                    "performance_level": "unknown",
                    "domain": "beauty",
                    "subdomain": "skincare",
                    "content_intent": "how_to",
                    "profile_version": "beauty-v1",
                    "risk_level": "low",
                }
            ],
        }
    ]


class FakeClient:
    def __init__(self, collection: FakeCollection):
        self.collection = collection
        self.collection_kwargs = None

    def get_or_create_collection(self, **kwargs):
        self.collection_kwargs = kwargs
        return self.collection


def test_query_similar_adds_exact_domain_subdomain_where_filter(monkeypatch, tmp_path):
    collection = FakeCollection()

    monkeypatch.setattr("memory.vector_memory.chromadb.PersistentClient", lambda path: FakeClient(collection))
    monkeypatch.setattr("memory.vector_memory.embed_texts", lambda texts: [[0.1, 0.2, 0.3] for _ in texts])

    memory = XHSVectorMemory(persist_dir=tmp_path / "chroma")
    results = memory.query_similar(
        query_text="sleep routine",
        n_results=3,
        domain="wellness",
        subdomain="sleep",
    )

    assert collection.query_calls == [
        {
            "query_embeddings": [[0.1, 0.2, 0.3]],
            "n_results": 3,
            "where": {
                "$and": [
                    {"domain": {"$eq": "wellness"}},
                    {"subdomain": {"$eq": "sleep"}},
                ]
            },
            "include": ["documents", "metadatas", "distances"],
        }
    ]
    assert results[0]["metadata"] == {"domain": "wellness", "subdomain": "sleep"}


def test_query_similar_rejects_unscoped_lookup_without_allow_global(monkeypatch, tmp_path):
    collection = FakeCollection()

    monkeypatch.setattr("memory.vector_memory.chromadb.PersistentClient", lambda path: FakeClient(collection))
    monkeypatch.setattr("memory.vector_memory.embed_texts", lambda texts: [[0.1, 0.2, 0.3] for _ in texts])

    memory = XHSVectorMemory(persist_dir=tmp_path / "chroma")

    with pytest.raises(ValueError, match="query_similar requires both domain and subdomain unless allow_global=True"):
        memory.query_similar(query_text="sleep routine")


def test_upsert_content_sanitizes_and_preserves_domain_partition_metadata(monkeypatch, tmp_path):
    collection = FakeCollection()

    monkeypatch.setattr("memory.vector_memory.chromadb.PersistentClient", lambda path: FakeClient(collection))
    monkeypatch.setattr("memory.vector_memory.embed_texts", lambda texts: [[0.4, 0.5] for _ in texts])

    memory = XHSVectorMemory(persist_dir=tmp_path / "chroma")
    memory.upsert_content(
        content_id="content-1",
        embedding_text="sleep routine content",
        metadata={
            "domain": "wellness",
            "subdomain": "sleep",
            "content_intent": "how_to",
            "profile_version": "wellness-v1",
            "risk_level": "low",
            "strategy_tags": ["sleep", "routine"],
        },
    )

    assert collection.upsert_calls == [
        {
            "ids": ["content-1"],
            "documents": ["sleep routine content"],
            "embeddings": [[0.4, 0.5]],
            "metadatas": [
                {
                    "domain": "wellness",
                    "subdomain": "sleep",
                    "content_intent": "how_to",
                    "profile_version": "wellness-v1",
                    "risk_level": "low",
                    "strategy_tags": "['sleep', 'routine']",
                }
            ],
        }
    ]
