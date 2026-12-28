# Aria for Aura Skincare

Aria is a browser voice assistant built with LiveKit Agents, Sarvam speech recognition and speech synthesis, and OpenRouter for real-time conversation and optional RAG over Aura's approved knowledge documents.

## Requirements

- Python 3.11 or newer
- Node.js 20.19+ or 22.12+
- LiveKit Cloud project credentials
- Sarvam API key with realtime STT access
- OpenRouter API key

## Local setup

1. Copy `.env.example` to `.env` and add your LiveKit, Sarvam, and OpenRouter credentials. Keep this file private.
2. Install the Python service:

   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   python -m pip install -e .
   ```

3. Install the browser dependencies:

   ```powershell
   npm install
   ```

4. Start the voice API in one terminal:

   ```powershell
   python -m uvicorn api:app --reload --host 127.0.0.1 --port 8000
   ```

5. Start the LiveKit agent in a second terminal:

   ```powershell
   python agent.py dev
   ```

6. Start the browser app in a third terminal:

   ```powershell
   npm run dev
   ```

Open the local URL printed by Vite to reach the public customer experience; no customer login is needed. To manage Aria, select Manager sign in and use the development demo credentials below. A browser microphone permission prompt is required for customer calls.

### Manager access

The customer experience is public and does not require an account. Manager settings, the support queue, and manager-account administration require signing in.

On a new development database, use the demo manager account:

- Username: `manager`
- Password: `AuraDemo2026!`

Managers can create, update, and delete other manager accounts. Passwords must be at least 12 characters. A manager cannot modify or delete their own account, and the last manager cannot be deleted.
The Voice & delivery settings provide voice, speed, and tone previews using the current selections; previews do not save or apply settings.

## Configuration and call behavior

- Local development uses SQLite at `data/aria.db`. Set `DATABASE_URL` in production to use persistent PostgreSQL (Supabase). Manager sessions use an HTTP-only cookie and expire after eight hours.
- The browser receives a short-lived, room-scoped LiveKit token from the API. Provider API keys remain on the server.
- Sarvam realtime STT handles turn detection and language input. For auto-detect and Hinglish, the agent follows Sarvam's detected transcript language and switches TTS between English and Hindi for each customer turn.
- `mock_orders.json` is the default set of six synthetic orders. Signed-in managers can view, add, edit, or delete database-backed sample orders and reset the dataset to this original file. Aria verifies both the order ID and phone last four digits before sharing details; cancellation requires a matching verification, Processing status, and an explicit spoken confirmation.
- `policies.json` contains Aura's published shipping, return, damage, cancellation, COD, discount, and medical-response policies. Manager-added instructions cannot override these policies or the verification/cancellation safeguards.
- The manager's Human support queue lets a manager join a queued customer's LiveKit room. The customer sees the handoff status, reason, and short summary; verified customer and order details are restricted to the manager queue. Aria ends its agent session only after a support participant actually joins.
- Call history is saved in the shared SQLite database and available only to signed-in managers. Each record includes a timestamped transcript, tools used, resolution details, and the voice settings for that call.
- The manager overview summarizes completed calls, resolved share, the most common captured reasons, and recent incomplete or handed-off calls; selecting a follow-up opens its full call record.
- Browser echo cancellation, noise suppression, and automatic gain control are enabled. Actual noise rejection and response latency depend on the browser, network, and provider services; the under-two-second goal needs measurement with real calls.
- The customer call page reports blocked or missing microphones, times out stalled connection steps, and displays a service-unavailable message when required voice providers are unconfigured or an active session closes with a provider error.
- If a call says Aria has not joined, check the agent terminal and allow outbound LiveKit Cloud traffic: `*.livekit.cloud` TCP 443, `*.turn.livekit.cloud` TCP 443, `*.host.livekit.cloud` UDP 3478, all hosts UDP 50000–60000, and TCP 7881. Run the [LiveKit connection test](https://livekit.com/webrtc/connection-test) from the same network. If the call says “Enable audio,” select it to allow browser playback.

## Production safeguards

Before deploying, set `ARIA_ENV=production` and provide all required provider credentials. On the first production startup with an empty database, set `ARIA_BOOTSTRAP_MANAGER_USERNAME` and `ARIA_BOOTSTRAP_MANAGER_PASSWORD` to create the first manager, then remove them. Production does not create the development demo account. Replace the sample order store with a production order service and add login rate limiting, data-retention controls, and secure audit procedures before handling real customer records.

Build the browser assets with `npm run build`; the FastAPI service serves the generated `dist` directory when present.


## Aura knowledge search (OpenRouter + Qdrant)

Aria now includes the reference project's document-grounded RAG workflow, adapted for Aura Skincare:

- **OpenRouter** generates short answers grounded in retrieved Aura documents.
- **Sentence Transformers** creates semantic embeddings.
- **Qdrant** stores and searches the vector index. Local development uses disk persistence; production uses Qdrant Cloud when `QDRANT_URL` and `QDRANT_API_KEY` are configured.
- **Docling** extracts structured text from PDF knowledge documents.
- The LiveKit voice agent exposes `search_aura_knowledge` alongside the existing order, policy, cancellation, and human-handoff tools.

The reference ZIP's Lauki Phones PDFs and sample telecom customer data are deliberately not copied into Aura. Add only Aura-approved material to `knowledge/` (PDF, Markdown, TXT, or JSON). The included `knowledge/aura_policies.md` is the initial policy knowledge source; the existing `policies.json` remains authoritative for policy tool calls.

### Enable RAG

1. Copy `.env.example` to `.env` and set `OPENROUTER_API_KEY`. Keep all API keys private.
2. Install the expanded dependencies:

   ```powershell
   python -m pip install -e .
   ```

3. Add Aura-approved product FAQs, ingredient guides, product catalogues, and service documents to `knowledge/`.
4. Build or refresh the local vector index:

   ```powershell
   python ingest.py
   ```

5. Start the API, LiveKit agent, and Vite frontend using the existing commands above.

The OpenRouter API key is required for voice conversations. If the Qdrant index is not configured, knowledge-search questions receive a safe fallback rather than fabricated information. New documents must be re-ingested after changes.


### Production database and vector storage (Supabase + Qdrant Cloud)

1. In Supabase, open **Project Settings → Database → Connection string → URI**. Copy the **Session pooler** URI for a Render-hosted service if your direct database host is not reachable over IPv4. URL-encode special characters in the database password. Add it to Render as `DATABASE_URL`; set `ARIA_DB_SSLMODE=require`.
2. In Qdrant Cloud, create a cluster and copy its HTTPS cluster URL and API key into Render as `QDRANT_URL` and `QDRANT_API_KEY`.
3. Add the variables from `.env.example` to the Render service. Do not commit `.env` or expose either database key in browser-side variables.
4. Redeploy. The API creates the PostgreSQL tables automatically and seeds the six synthetic sample orders on a new database. Existing local SQLite records are not automatically copied; export/migrate them separately before switching if you need to retain them.
5. Rebuild the Aura knowledge index against the remote Qdrant cluster after deployment. Run `python ingest.py` in an environment with the same `QDRANT_URL`, `QDRANT_API_KEY`, `OPENROUTER_API_KEY`, and the approved `knowledge/` files. Ingestion recreates the configured collection, so it replaces the previous index.

`DATABASE_URL` is read by the server only. When it is absent, the application continues to use SQLite for local development and the existing tests. Qdrant similarly falls back to local persistence when `QDRANT_URL` is absent.

### Configuration notes

- `OPENROUTER_API_KEY`: OpenRouter key used by the voice agent and server-side RAG answer generator. `GROQ_API_KEY` is accepted as a legacy variable name, but its value is sent to OpenRouter.
- `OPENROUTER_MODEL`: OpenRouter model ID used by voice and RAG; defaults to `openai/gpt-oss-120b`. The legacy `GROQ_MODEL` setting is also accepted.
- `ARIA_DOCS_DIR`: knowledge document folder (default `knowledge`).
- `DATABASE_URL`: Supabase PostgreSQL connection URI. Leave unset to use local SQLite. `ARIA_DB_SSLMODE` defaults to `require`.
- `QDRANT_URL` and `QDRANT_API_KEY`: Qdrant Cloud cluster endpoint and API key. When both are set, the remote cluster is used; otherwise Qdrant uses local disk at `ARIA_QDRANT_PATH`.
- `ARIA_QDRANT_PATH`: local Qdrant persistence folder (default `data/qdrant`).
- `ARIA_QDRANT_COLLECTION`: vector collection name.
- `ARIA_EMBEDDING_MODEL`: Sentence Transformers embedding model.

The reference project's sample telecom records, plan details, network coverage, and PDFs are not used. Aura's six synthetic orders and all existing verification and cancellation safeguards are retained.
