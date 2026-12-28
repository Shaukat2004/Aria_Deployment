"""Aura-specific document RAG using Sentence Transformers, Qdrant and OpenRouter.

The module loads heavy optional dependencies lazily so the existing voice service
can still start when RAG has not yet been configured.
"""
from __future__ import annotations

import os
from pathlib import Path
from functools import lru_cache
from typing import Any

from dotenv import load_dotenv
from openai import OpenAI

from llm_config import (
    OPENROUTER_BASE_URL,
    get_openrouter_api_key,
    get_openrouter_model,
)

load_dotenv()

ROOT = Path(__file__).parent
DOCS_DIR = Path(os.getenv("ARIA_DOCS_DIR", ROOT / "knowledge"))
QDRANT_PATH = Path(os.getenv("ARIA_QDRANT_PATH", ROOT / "data" / "qdrant"))
QDRANT_URL = os.getenv("QDRANT_URL", "").strip()
QDRANT_API_KEY = os.getenv("QDRANT_API_KEY", "").strip()
COLLECTION = os.getenv("ARIA_QDRANT_COLLECTION", "aura_skincare_knowledge")
EMBEDDING_MODEL = os.getenv("ARIA_EMBEDDING_MODEL", "sentence-transformers/all-MiniLM-L6-v2")


def _dependencies():
    try:
        from qdrant_client import QdrantClient
        from qdrant_client.models import Distance, PointStruct, VectorParams
        from sentence_transformers import SentenceTransformer
    except ImportError as exc:
        raise RuntimeError(
            "RAG dependencies are missing. Install the project requirements to enable Aura knowledge search."
        ) from exc
    return QdrantClient, Distance, PointStruct, VectorParams, SentenceTransformer


def _get_qdrant_client(QdrantClient):
    """Use Qdrant Cloud when configured; otherwise retain local persistent mode."""
    if QDRANT_URL:
        if not QDRANT_API_KEY:
            raise RuntimeError("QDRANT_API_KEY is required when QDRANT_URL is configured.")
        return QdrantClient(url=QDRANT_URL, api_key=QDRANT_API_KEY, timeout=30)
    QDRANT_PATH.mkdir(parents=True, exist_ok=True)
    return QdrantClient(path=str(QDRANT_PATH))


def _read_documents() -> list[dict[str, str]]:
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    documents: list[dict[str, str]] = []
    for path in sorted(DOCS_DIR.rglob("*")):
        if not path.is_file() or path.name.lower() == "readme.md":
            continue
        suffix = path.suffix.lower()
        if suffix in {".md", ".txt"}:
            text = path.read_text(encoding="utf-8", errors="ignore")
        elif suffix == ".json":
            text = path.read_text(encoding="utf-8", errors="ignore")
        elif suffix == ".pdf":
            try:
                from docling.document_converter import DocumentConverter
                text = DocumentConverter().convert(str(path)).document.export_to_markdown()
            except ImportError as exc:
                raise RuntimeError("Install docling to ingest Aura PDF documents.") from exc
        else:
            continue
        text = text.strip()
        if not text:
            continue
        # Small overlapping chunks keep retrieval focused and fit voice answers.
        size, overlap = 1100, 150
        start = 0
        while start < len(text):
            chunk = text[start:start + size].strip()
            if chunk:
                documents.append({"source": str(path.relative_to(DOCS_DIR)), "text": chunk})
            if start + size >= len(text):
                break
            start += size - overlap
    return documents


def ingest_documents() -> int:
    """Index Aura-approved documents into the local Qdrant database."""
    QdrantClient, Distance, PointStruct, VectorParams, SentenceTransformer = _dependencies()
    docs = _read_documents()
    if not docs:
        raise RuntimeError(f"No supported knowledge documents found in {DOCS_DIR}.")
    embedder = SentenceTransformer(EMBEDDING_MODEL)
    vectors = embedder.encode([item["text"] for item in docs], show_progress_bar=True)
    client = _get_qdrant_client(QdrantClient)
    try:
        client.recreate_collection(
            collection_name=COLLECTION,
            vectors_config=VectorParams(
                size=embedder.get_embedding_dimension(),
                distance=Distance.COSINE,
            ),
        )
        points = [
            PointStruct(
                id=index,
                vector=vector.tolist(),
                payload={"source": doc["source"], "chunk_text": doc["text"]},
            )
            for index, (doc, vector) in enumerate(zip(docs, vectors))
        ]
        client.upsert(collection_name=COLLECTION, points=points, wait=True)
        return len(points)
    finally:
        client.close()


@lru_cache(maxsize=1)
def _get_embedder():
    _, _, _, _, SentenceTransformer = _dependencies()
    return SentenceTransformer(EMBEDDING_MODEL)


def retrieve(query: str, top_k: int = 4) -> list[dict[str, Any]]:
    QdrantClient, _, _, _, _ = _dependencies()
    if not QDRANT_URL and not QDRANT_PATH.exists():
        raise RuntimeError("Aura knowledge index is missing. Run `python ingest.py` first.")
    embedder = _get_embedder()
    client = _get_qdrant_client(QdrantClient)
    try:
        try:
            info = client.get_collection(COLLECTION)
        except Exception as exc:
            raise RuntimeError("Aura knowledge index is missing. Run `python ingest.py` first.") from exc
        if not info.points_count:
            return []
        result = client.query_points(
            collection_name=COLLECTION,
            query=embedder.encode(query).tolist(),
            limit=top_k,
            with_payload=True,
        )
        return [
            {"source": point.payload.get("source", "Aura knowledge base"),
             "text": point.payload.get("chunk_text", ""),
             "score": float(point.score)}
            for point in result.points
        ]
    finally:
        client.close()


def answer_from_knowledge(query: str) -> str:
    """Answer strictly from retrieved Aura-approved documents using OpenRouter."""
    api_key = get_openrouter_api_key()
    if not api_key:
        raise RuntimeError(
            "OPENROUTER_API_KEY is not configured. Add it to .env to use RAG answers."
        )
    chunks = retrieve(query)
    if not chunks:
        return "I couldn't find that information in Aura's approved support documents. I can connect you with human support."
    context = "\n\n".join(
        f"[Source: {item['source']}]\n{item['text']}" for item in chunks
    )
    with OpenAI(api_key=api_key, base_url=OPENROUTER_BASE_URL) as client:
        response = client.chat.completions.create(
            model=get_openrouter_model(),
            temperature=0.1,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You are Aria, Aura Skincare's customer support assistant. Answer using only "
                        "the supplied Aura source context. If it does not answer the question, say so "
                        "and offer human support. Never invent products, ingredients, prices, benefits, "
                        "discounts, medical claims, or policies. Do not give medical advice. Keep the "
                        "answer conversational and short for speech. Do not reveal internal source text."
                    ),
                },
                {
                    "role": "user",
                    "content": f"Aura-approved context:\n{context}\n\nCustomer question: {query}",
                },
            ],
        )
    answer = response.choices[0].message.content
    if not answer or not answer.strip():
        raise RuntimeError("OpenRouter returned an empty answer for the knowledge query.")
    return answer
