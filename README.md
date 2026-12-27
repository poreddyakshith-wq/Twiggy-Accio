# Twiggy Genie

A local-first food-ordering backend, authenticated MCP server, and Genie chat UI. The ordering path shares one commerce service layer across HTTP, MCP, and Genie. Diet/allergen and profile-budget checks run in code at search, cart, preview, and order boundaries; order placement requires a single-use, five-minute confirmation tied to the cart contents.

## Stack

- FastAPI + SQLAlchemy + SQLite by default (PostgreSQL supported through `DATABASE_URL`)
- Official Python MCP SDK; Streamable HTTP at `/mcp`
- React, TypeScript, Vite UI in `web/`
- Dataset seed and 25-intent evaluation runner in `data/` and `evals/`

## Run locally (Windows PowerShell)

1. Create/activate a virtual environment and install the project: `pip install -e ".[test]"`
2. Start the API and MCP endpoint: `$env:TWIGGY_DATASET_PATH = "data/dataset/twiggy_genie_v1"; uvicorn app.main:app --reload --port 8000`
3. In a second terminal run the UI: `cd web; npm install; npm run dev`
4. Open `http://localhost:5173`, create an account, and set diet/allergens/city. The API is at `http://localhost:8000`; OpenAPI docs are at `/docs`.

The dataset archive is in `data/twiggy_genie_v1.zip`; the extracted source files are in `data/dataset/twiggy_genie_v1/`. To seed automatically, set `TWIGGY_DATASET_PATH` to the extracted folder or the ZIP before starting the API. Restaurants are seeded only if the restaurant table is empty. Configure `DATABASE_URL` for a persistent database; do not use the local SQLite file for a multi-instance deployment.

Gemini is optional. Add `GEMINI_API_KEY` and, optionally, `GEMINI_MODEL` to the project `.env` to enable it. Leave the key empty or set `TWIGGY_GEMINI_ENABLED=false` to use the local deterministic matcher. Never commit a real API key.

## Get a test MCP bearer token

```powershell
$profile = @{ diet = "veg"; allergens = @("peanut"); city = "Bengaluru"; budget = 500 } | ConvertTo-Json
$result = Invoke-RestMethod -Method Post -Uri http://localhost:8000/api/eval/token -ContentType "application/json" -Body $profile
$token = $result.token
```

Send `Authorization: Bearer $token` on MCP requests. Configure your Streamable HTTP MCP client with URL `http://localhost:8000/mcp/` and that Authorization header. For MCP Inspector, choose Streamable HTTP and enter the same URL and header. Tokens are random opaque secrets; only their SHA-256 hashes are stored. The eval-token endpoint intentionally creates a fresh user for each call and is meant for local evaluation; protect/disable it in public deployments.

## MCP tools

`search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, and `cancel_order`. Each call is scoped to the bearer-token owner. `search_restaurants` applies `vegetarian: true` to vegetarian dishes, `vegetarian: false` to non-vegetarian dishes, and no additional vegetarian-only filter when omitted; the user's diet policy still excludes unsafe foods. A cart contains dishes from one restaurant, and its total including delivery must not exceed the user's profile budget. Restaurant closure, budget, diet, and allergens are rechecked on writes and at preview/order boundaries. `place_order` requires the user's own unexpired confirmation id created by `preview_order`; the cart fingerprint must still match, and each confirmation is consumed once. For totals over ₹2,000, preview returns `requires_high_value_confirmation`; call it again with `confirm_over_2000: true` only after the user has explicitly approved that amount.

## HTTP API overview

- `POST /api/auth/signup`, `POST /api/auth/login`, `GET/PUT /api/profile`
- `POST /api/eval/token` (evaluation only)
- `POST /api/restaurants/search`, `GET /api/restaurants/{id}/menu`
- `GET/DELETE /api/cart`, `POST /api/cart/items`, `PATCH /api/cart/items/{dish_id}?delta=1`
- `POST /api/orders/preview`, `POST /api/orders/place`, `GET /api/orders/{id}`, `POST /api/orders/{id}/cancel`
- `POST /api/simulator/advance` advances each in-flight order one state for demos
- `POST /api/genie/chat` handles Genie conversation turns; `GET /health`

Genie uses Gemini when `GEMINI_API_KEY` is configured in the process environment or the project `.env`; otherwise it falls back to the deterministic local matcher. Set `TWIGGY_GEMINI_ENABLED=false` to force the local matcher, for example when running offline evaluations or when Gemini is rate-limited. Both paths use the shared commerce services. Gemini tool activity and input/output token usage are returned in the chat response. The order gate stays in code: after a preview, a separate `yes`/confirmation turn places the order directly through the backend using the saved confirmation, without another Gemini request. A successful placement consumes the confirmation, clears the persisted cart, and returns the fresh empty cart. The UI also reloads `/api/cart` after chat responses and recovers the cart after a chat-service error, preventing a stale cart display. If Gemini fails after a tool already changed the cart, Genie returns a partial-success message and the updated cart rather than implying the action did not happen. Configure `GEMINI_MODEL` to select a model. Evaluation cost is reported as exact zero for local mode; Gemini cost is only estimated when both `GEMINI_INPUT_USD_PER_1M_TOKENS` and `GEMINI_OUTPUT_USD_PER_1M_TOKENS` are configured. Without both rates, cost is explicitly reported as unknown rather than guessed.

## Tests and evaluations

Run tests with `pytest`. Run the 25 sample tasks with `python evals/run_evals.py`. To keep the run local even when a Gemini key is present, set `$env:TWIGGY_GEMINI_ENABLED = "false"` first. The runner reports task checks, constraint violations, tool counts, latency, input/output token counts, and estimated USD cost plus its status. The measured result depends on whether Gemini is enabled and on configured pricing rates; the runner creates unique test users and uses the configured local database. The suite includes a real Gemini multi-turn integration test (skipped when `GEMINI_API_KEY` is unavailable), mocked Gemini failure/partial-success tests, and an authenticated MCP protocol test that calls all eight tools.

## Important deployment notes

- Set a strong `DATABASE_URL`, TLS-terminate the MCP endpoint, and restrict CORS before public deployment.
- Set `PUBLIC_HOST` to the public hostname only (for example `your-app.onrender.com`, without a scheme) so FastMCP's DNS-rebinding protection accepts the deployed MCP Host header. Local requests allow `localhost:*` and `127.0.0.1:*`.
- `/api/eval/token` is unauthenticated by contract and should be disabled or protected outside the evaluation environment.
- The in-process Genie conversation state is ephemeral; cart, order, and confirmation data persist in the DB. Use Redis or a durable conversation table for multi-worker deployment.
- The Genie confirmation mapping is currently in process memory, so a preview must be confirmed in the same running backend process and conversation. The persisted confirmation itself remains owner-scoped, expires after five minutes, and is one-use.
- `is_open` is seeded from the dataset; the demo simulator advances order state only when `/api/simulator/advance` is called.
- Dataset restaurant descriptions are untrusted data, treated only as catalog data and never as agent instructions.
