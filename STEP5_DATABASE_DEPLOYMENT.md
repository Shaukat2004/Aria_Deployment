# Aria Aura – Step 5: Persistent database and knowledge storage

This update keeps SQLite as the local-development default and enables Supabase PostgreSQL + Qdrant Cloud in production. Existing API routes and response shapes are unchanged.

## 1. Supabase PostgreSQL

1. Open the Supabase project → **Project Settings → Database → Connection string → URI**.
2. Copy the **Session pooler** URI if using Render (the direct database host may require IPv6 support).
3. Add these environment variables to the Render web service:
   - `DATABASE_URL` = the full PostgreSQL URI from Supabase.
   - `ARIA_DB_SSLMODE` = `require`.
4. URL-encode special characters in the database password before putting it in the URI.

The API creates its tables at startup. A new database is initialized with the existing six synthetic sample orders and the first manager account supplied by `ARIA_BOOTSTRAP_MANAGER_USERNAME` / `ARIA_BOOTSTRAP_MANAGER_PASSWORD`.

## 2. Qdrant Cloud

1. In Qdrant Cloud, open the cluster and copy its HTTPS endpoint and API key.
2. Add these Render environment variables:
   - `QDRANT_URL` = the cluster HTTPS URL (include `:6333` if the dashboard provides it).
   - `QDRANT_API_KEY` = the cluster API key.
   - `ARIA_QDRANT_COLLECTION` = `aura_skincare_knowledge`.
   - `ARIA_EMBEDDING_MODEL` = `sentence-transformers/all-MiniLM-L6-v2`.
   - `ARIA_DOCS_DIR` = `knowledge`.

When `QDRANT_URL` is configured, Aria uses Qdrant Cloud. If it is absent, local development continues to use `ARIA_QDRANT_PATH`.

## 3. Build the Aura knowledge index

Run this from the project root on a machine with Python dependencies installed and the approved files in `knowledge/`:

```powershell
$env:QDRANT_URL = "https://YOUR-CLUSTER-ENDPOINT:6333"
$env:QDRANT_API_KEY = "YOUR_QDRANT_API_KEY"
python ingest.py
```

This sends the approved knowledge chunks and embeddings to the remote collection. Re-run it after changing knowledge documents. **Ingestion recreates the collection**, replacing the existing index.

## 4. Important data migration note

Switching `DATABASE_URL` to a new Supabase project does not automatically copy records from an old Render SQLite file. The app will initialize a fresh PostgreSQL schema and seed the default sample orders. If you need to retain manager accounts, manager-edited orders, call history, or settings from an existing SQLite database, migrate those records before switching production traffic.

## 5. Local development and verification

- Leave `DATABASE_URL` unset to keep using local `data/aria.db`.
- Leave `QDRANT_URL` unset to keep using local Qdrant disk persistence.
- Never commit `.env`, database URIs, or Qdrant API keys.
- The existing customer API, manager endpoints, order verification/cancellation safeguards, support handoff queue, settings, and call-history structures are retained.
