# 🔭 CodeLens AI

An AI-powered codebase understanding platform. Upload any GitHub repository or ZIP file, then chat with it, trace code flows, analyze architecture, investigate bugs, generate documentation, and visualize dependencies — all grounded in your actual source code via RAG.

---

## Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                        Frontend (React)                      │
│  Landing → Auth → Dashboard → Workspace                      │
│  Chat · Architecture · Graph · Search · Debug · Docs         │
└─────────────────────────┬───────────────────────────────────┘
                          │ HTTP/REST
┌─────────────────────────▼───────────────────────────────────┐
│                    FastAPI Backend                            │
│  /auth  /repositories  /chat  /analyze                       │
│                                                               │
│  ┌──────────────┐  ┌──────────────┐  ┌──────────────────┐   │
│  │  Processing  │  │   RAG Stack  │  │    Graph Store   │   │
│  │  Pipeline    │  │              │  │                  │   │
│  │  1. Clone    │  │ SentenceXfmr │  │  Neo4j (opt.)    │   │
│  │  2. Parse    │  │ all-MiniLM   │  │  File relations  │   │
│  │  3. Chunk    │  │ ChromaDB     │  │  Import graphs   │   │
│  │  4. Embed    │  │ Groq LLM     │  │                  │   │
│  │  5. Store    │  │ llama3-70b   │  │                  │   │
│  └──────────────┘  └──────────────┘  └──────────────────┘   │
│                                                               │
│  PostgreSQL (users, repos, chats, messages, jobs)            │
└─────────────────────────────────────────────────────────────┘
```

## Project Structure

```
codelens/
├── backend/
│   ├── app/
│   │   ├── api/           # Route handlers
│   │   ├── auth/          # JWT, bcrypt
│   │   ├── config/        # Settings (pydantic-settings)
│   │   ├── database/      # AsyncSQLAlchemy session
│   │   ├── graph/         # Neo4j service
│   │   ├── models/        # SQLAlchemy ORM models
│   │   ├── parsers/       # Code parsing (tree-sitter + regex)
│   │   ├── rag/           # Embeddings, ChromaDB, Groq LLM
│   │   ├── schemas/       # Pydantic request/response schemas
│   │   ├── services/      # GitHub/ZIP ingestion, processing pipeline
│   │   ├── utils/         # Helper functions
│   │   └── main.py        # FastAPI app + lifespan
│   ├── chroma_db/         # Persisted vector store
│   ├── repositories/      # Temp clone directory
│   ├── requirements.txt
│   └── .env               # Local-only secrets; do not commit
│
└── frontend/
    ├── src/
    │   ├── components/
    │   │   └── workspace/ # ChatPanel, ArchitecturePanel, GraphPanel, etc.
    │   ├── context/       # AuthContext
    │   ├── pages/         # Landing, Auth, Dashboard, Workspace, Settings
    │   ├── routes/        # ProtectedRoute
    │   ├── services/      # API client (axios)
    │   ├── App.tsx
    │   └── main.tsx
    └── package.json
```

---

## Prerequisites

- Python 3.10+
- Node.js 18+
- PostgreSQL 14+ (or Supabase)
- Git in PATH
- [Groq API key](https://console.groq.com) (free)

---

## Backend Setup

### 1. Create database

```bash
# Local PostgreSQL
createdb codelens

# Or use Supabase (free tier) — copy the connection string
```

### 2. Install dependencies

```bash
cd codelens/backend
python -m venv venv
source venv/bin/activate       # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

### 3. Configure environment

```bash
cp .env.example .env
```

Edit `backend/.env`:

```env
GROQ_API_KEY=your_key_here
DATABASE_URL=postgresql+asyncpg://postgres:password@localhost:5432/codelens
DATABASE_URL_SYNC=postgresql://postgres:password@localhost:5432/codelens
JWT_SECRET=run_openssl_rand_hex_32_and_paste_here
```

### 4. Start backend

```bash
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

Tables are created automatically on first start.

API docs: http://localhost:8000/docs

---

## Frontend Setup

```bash
cd codelens/frontend
npm install
npm run dev
```

Open: http://localhost:5173

---

## API Reference

| Method | Endpoint | Description |
|--------|----------|-------------|
| POST | `/api/v1/auth/signup` | Create account |
| POST | `/api/v1/auth/login` | Login, get JWT |
| GET  | `/api/v1/auth/me` | Current user |
| POST | `/api/v1/auth/google` | Verify a Firebase Google ID token and sign in |
| POST | `/api/v1/auth/google/link` | Link Google to the authenticated account |
| POST | `/api/v1/auth/refresh` | Rotate the HttpOnly refresh-token cookie |
| POST | `/api/v1/auth/logout` | Revoke the current refresh session |
| POST | `/api/v1/repositories/github` | Index GitHub repo |
| POST | `/api/v1/repositories/zip` | Index ZIP upload |
| GET  | `/api/v1/repositories` | List user's repos |
| GET  | `/api/v1/repositories/:id/status` | Processing status |
| POST | `/api/v1/chat/:repoId/message` | Send chat message |
| GET  | `/api/v1/chat/:repoId/chats` | List chats |
| POST | `/api/v1/analyze/architecture` | Analyze architecture |
| POST | `/api/v1/analyze/flow` | Trace code flow |
| POST | `/api/v1/analyze/bug` | Investigate bug |
| POST | `/api/v1/analyze/documentation` | Generate README |
| POST | `/api/v1/analyze/onboarding` | Generate onboarding guide |
| GET  | `/api/v1/analyze/graph/:repoId` | Dependency graph |
| POST | `/api/v1/analyze/search` | Semantic code search |

---

## RAG Pipeline

```
Repository
  └─► File Scanner (supported: .py .js .ts .tsx .jsx .java)
        └─► Code Parser (regex AST extraction: functions, classes, imports)
              └─► Semantic Chunker (1000 chars, 200 overlap + context headers)
                    └─► SentenceTransformer (all-MiniLM-L6-v2, normalized)
                          └─► ChromaDB (cosine similarity, persistent)
                                └─► Query: embed → top-7 chunks → Groq prompt
                                      └─► openai/gpt-oss-20b → grounded answer
```

---

## Neo4j (Optional)

Neo4j enables full dependency graph visualization and Graph RAG.

```env
NEO4J_ENABLED=true
NEO4J_URI=bolt://localhost:7687
NEO4J_USER=neo4j
NEO4J_PASSWORD=your_password
```

Use [Neo4j Aura Free](https://neo4j.com/cloud/platform/aura-graph-database/) for a cloud-hosted option.

When disabled (default), dependency graphs are built from the PostgreSQL `repository_files` table using import analysis.

---

## Deployment

### Backend → Render

1. Create a new Web Service on [Render](https://render.com)
2. Set root to `backend/`
3. Build: `pip install -r requirements.txt`
4. Start with one worker: `uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1`
5. Add all `.env` values as environment variables
6. Set `CORS_ORIGINS` to include the exact frontend origin `https://codelens-v1cn.vercel.app` (and any other deployed frontend domains), and keep `CORS_ALLOW_CREDENTIALS=true` for refresh-cookie requests. Do not use wildcard origins with credentials.
7. Make sure the Render service uses Python `3.11.9` if you are deploying as a Python service; Python `3.14` will try to build `pydantic-core` from source and fail on Render

The backend keeps the embedding model and vector store out of startup and `/health`. The default `all-MiniLM-L6-v2` embedding model loads on the first RAG request through CPU ONNX Runtime; this avoids importing PyTorch for the default model. The first request may take longer while the model is downloaded and initialized. Keep the service at one Uvicorn worker on a 512 MiB instance. Custom `EMBEDDING_MODEL` values continue to use Sentence Transformers and PyTorch.

### Frontend → Vercel

1. Import repo on [Vercel](https://vercel.com)
2. Set root to `frontend/`
3. Add env var: `VITE_API_BASE_URL=https://your-backend.onrender.com`
4. Use the backend root URL only; the client automatically appends `/api/v1` for production requests

### Database → Supabase

1. Create a project on [Supabase](https://supabase.com)
2. Copy the PostgreSQL connection string. For Render on IPv4, choose Supabase **Session Pooler**. Use the exact pooler hostname and username from the dashboard; do not use the direct `db.<project-ref>.supabase.co` hostname. The shared session pooler uses port `5432`.
3. Use it as `DATABASE_URL`. The backend accepts `postgres://`, `postgresql://`, and `postgresql+asyncpg://` URLs; standard PostgreSQL schemes are normalized to `asyncpg`. Preserve the pooler hostname, port, encoded credentials, and `sslmode=require` query parameter exactly as shown in Supabase.

`/health` is a liveness check and does not connect to PostgreSQL. `/health/ready` performs a lightweight database check and returns `503` while the database is unavailable.

---

## Environment Variables

Use `backend/.env` for backend secrets and `frontend/.env` for browser-safe frontend values.

| Variable | Put it in | Where it comes from | What it does |
|----------|-----------|---------------------|--------------|
| `GROQ_API_KEY` | `backend/.env` | Groq Console > API keys | LLM requests for chat and analysis |
| `GROQ_MODEL` | Render / `backend/.env` | Defaults to `openai/gpt-oss-20b` | Groq model used for RAG and analysis; change only to a model available to the account |
| `DATABASE_URL` | Render / `backend/.env` | Supabase Session Pooler or your PostgreSQL host | App's async PostgreSQL connection; preserve `sslmode=require` |
| `DATABASE_URL_SYNC` | `backend/.env` | Supabase or your PostgreSQL host | Separate sync tooling; not used by the app runtime |
| `DATABASE_CONNECT_TIMEOUT` | Render / `backend/.env` | `10` seconds by default | Bounds connection attempts during startup and readiness checks |
| `JWT_SECRET` | `backend/.env` | Generate locally with `secrets.token_hex(32)` | Signs user JWTs |
| `SUPABASE_URL` | `backend/.env` | Supabase Project Settings > API | Supabase project endpoint |
| `SUPABASE_KEY` | `backend/.env` | Supabase Project Settings > API | Supabase anon key |
| `SUPABASE_SERVICE_ROLE_KEY` | `backend/.env` | Supabase Project Settings > API | Privileged server access |
| `FIREBASE_PROJECT_ID` | `backend/.env` | Firebase Console > Project settings | Firebase admin auth |
| `FIREBASE_PRIVATE_KEY` | `backend/.env` | Firebase service account JSON | Firebase admin auth |
| `FIREBASE_CLIENT_EMAIL` | `backend/.env` | Firebase service account JSON | Firebase admin auth |
| `STRIPE_SECRET_KEY` | `backend/.env` | Stripe Dashboard > Developers > API keys | Payment API access |
| `STRIPE_WEBHOOK_SECRET` | `backend/.env` | Stripe Dashboard > Webhooks | Verifies Stripe webhooks |
| `STRIPE_PRICE_ID_PRO` | `backend/.env` | Stripe Dashboard > Products | Monthly plan price |
| `STRIPE_PRICE_ID_PRO_YEARLY` | `backend/.env` | Stripe Dashboard > Products | Yearly plan price |
| `R2_ACCOUNT_ID` | `backend/.env` | Cloudflare Dashboard > R2 | R2 bucket account |
| `R2_ACCESS_KEY_ID` | `backend/.env` | Cloudflare R2 API tokens | R2 access key |
| `R2_SECRET_ACCESS_KEY` | `backend/.env` | Cloudflare R2 API tokens | R2 secret key |
| `GITHUB_CLIENT_ID` | `backend/.env` | GitHub Developer Settings > OAuth Apps | GitHub OAuth login |
| `GITHUB_CLIENT_SECRET` | `backend/.env` | GitHub Developer Settings > OAuth Apps | GitHub OAuth login |
| `NEO4J_URI` | `backend/.env` | Neo4j Aura or local Neo4j | Optional graph database |
| `NEO4J_USER` | `backend/.env` | Neo4j Aura or local Neo4j | Neo4j login |
| `NEO4J_PASSWORD` | `backend/.env` | Neo4j Aura or local Neo4j | Neo4j login |
| `VITE_API_BASE_URL` | `frontend/.env` | Your deployed backend URL | Tells the frontend where the API lives |
| `VITE_FIREBASE_API_KEY` | `frontend/.env` | Firebase Console > Project settings > Web app | Firebase browser auth |
| `VITE_FIREBASE_AUTH_DOMAIN` | `frontend/.env` | Firebase Console > Project settings > Web app | Firebase browser auth |
| `VITE_FIREBASE_PROJECT_ID` | `frontend/.env` | Firebase Console > Project settings > Web app | Firebase browser auth |
| `VITE_FIREBASE_STORAGE_BUCKET` | `frontend/.env` | Firebase Console > Project settings > Web app | Firebase browser auth |
| `VITE_FIREBASE_MESSAGING_SENDER_ID` | `frontend/.env` | Firebase Console > Project settings > Web app | Firebase browser auth |
| `VITE_FIREBASE_APP_ID` | `frontend/.env` | Firebase Console > Project settings > Web app | Firebase browser auth |
| `VITE_STRIPE_PUBLISHABLE_KEY` | `frontend/.env` | Stripe Dashboard > Developers > API keys | Stripe checkout in the browser |
| `VITE_POSTHOG_API_KEY` | `frontend/.env` | PostHog project settings | Browser analytics |

If you only want the minimum working deployment, fill these first: `GROQ_API_KEY`, `DATABASE_URL`, `DATABASE_URL_SYNC`, `JWT_SECRET`, and `VITE_API_BASE_URL`. The optional services can stay blank until you actually use them.

---

## Google Authentication and Sessions

The login and signup pages support email/password and Firebase Google Sign-In. The browser sends a Firebase ID token to the backend; the backend verifies the token with Firebase Admin and only then creates or looks up the CodeLens user. Browser-provided UID, email, and profile claims are not trusted.

### Configure Firebase

1. In Firebase Console, enable **Authentication → Sign-in method → Google**.
2. Add `localhost` and every production/preview frontend hostname to **Authentication → Settings → Authorized domains**.
3. Configure the backend environment on Render:
   - `FIREBASE_AUTH_ENABLED=true`
   - `FIREBASE_PROJECT_ID`, `FIREBASE_CLIENT_EMAIL`, and `FIREBASE_PRIVATE_KEY` from the Firebase service-account credentials
   - Keep the service-account email's project and the private key from the same Firebase project; the private key may use PEM newlines or literal `\n` separators
   - `JWT_SECRET` and `DATABASE_URL` as usual
   - `CORS_ORIGINS` as a comma-separated list containing the exact frontend origins, including `https://codelens-v1cn.vercel.app`; keep `CORS_ALLOW_CREDENTIALS=true`
   - `ENVIRONMENT=production` to enable Secure, cross-site refresh cookies
4. Configure these browser-safe Vite variables in Vercel (and `frontend/.env` for local development): `VITE_FIREBASE_API_KEY`, `VITE_FIREBASE_AUTH_DOMAIN`, `VITE_FIREBASE_PROJECT_ID`, `VITE_FIREBASE_STORAGE_BUCKET`, `VITE_FIREBASE_MESSAGING_SENDER_ID`, `VITE_FIREBASE_APP_ID`. `VITE_FIREBASE_PROJECT_ID` must match the backend `FIREBASE_PROJECT_ID`.
5. Set `VITE_API_BASE_URL` to the backend origin in Vercel. Firebase web configuration values are public client configuration, not service-account credentials; never put the Firebase private key or other backend secrets in a `VITE_*` variable.

### Apply the database update

Before deploying the new backend, run [002_google_auth_and_sessions.sql](./backend/migrations/002_google_auth_and_sessions.sql) once against the existing Supabase PostgreSQL database (for example, in the Supabase SQL Editor). It makes `hashed_password` nullable for Google-only accounts and adds Firebase profile fields plus refresh-session and rate-limit tables. The migration expects `users.id` to be `VARCHAR(36)`, matching the current SQLAlchemy model; inspect the existing column type before applying if the database was created from the legacy `001_initial_schema.sql` (`UUID`). The API's existing `create_all` startup only creates missing tables; it does not alter the existing `users` table.

### Session behavior

Access JWTs are kept in browser memory and refreshed automatically. Firebase's browser auth persistence is also memory-only; refresh tokens are opaque, stored hashed in PostgreSQL, rotated on use, and sent only as HttpOnly cookies. Production cookies use `Secure` and `SameSite=None`; HTTPS is required. The backend also honors Render's `X-Forwarded-Proto` header when choosing cookie attributes, so these settings remain correct even if `ENVIRONMENT` was not set. Ensure CORS allows the exact frontend origin with credentials. Some browsers block third-party cookies between unrelated Vercel and Render domains; using frontend and API custom domains under the same site avoids that limitation.

Existing email/password users link Google from **Settings** after signing in. Linking requires the Google account's verified email to match the currently authenticated CodeLens account; a Google login with an email already in use is not silently linked. Login, signup, Google login, and account linking are rate-limited to 10 attempts per minute per client IP and endpoint. Authentication state is no longer persisted in `localStorage`; users with an old pre-refresh-token session will need to sign in again after deployment.

---

## Example Usage

1. **Sign up** at `http://localhost:5173/signup`
2. **Add Repository** → paste `https://github.com/tiangolo/fastapi`
3. Wait ~60s for processing (status bar in dashboard)
4. **Open Workspace** → Chat tab
5. Ask: *"How does dependency injection work in FastAPI?"*
6. See grounded answer with file citations and source chunks
7. Switch to **Architecture** → click "Analyze Architecture"
8. Switch to **Debug** → paste a stack trace for root cause analysis
