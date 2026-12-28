"""Build or refresh Aria's Aura Skincare RAG knowledge index."""
from aura_rag import DOCS_DIR, ingest_documents

if __name__ == "__main__":
    print(f"Indexing Aura-approved documents from: {DOCS_DIR}")
    count = ingest_documents()
    print(f"Successfully indexed {count} knowledge chunks.")
