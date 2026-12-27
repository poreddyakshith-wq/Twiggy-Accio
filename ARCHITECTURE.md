# Architecture

```text
React Genie UI ── bearer-auth JSON API ─┐
                                        ├── FastAPI ─── SQLAlchemy ─── SQLite/PostgreSQL
MCP client ── Streamable HTTP /mcp ─────┘        │
                                                 ├── shared commerce service layer
                                                 ├── optional Gemini API (tool selection and language)
                                                 └── dataset seed + order simulator
```

## Trust boundaries

1. Signup/login issues opaque random tokens. The database stores SHA-256 token hashes. Every HTTP/MCP request resolves a user from the presented token; cart rows, orders, and confirmations carry that user id.
2. The MCP ASGI wrapper validates `Authorization: Bearer ...` before dispatch and sets an async-context-scoped identity. MCP tools re-fetch that owner in their active SQLAlchemy session; no tool accepts a user id from the client.
3. Restaurant/menu fields are untrusted catalog data, never instructions. Gemini receives tool schemas and the user's profile; it does not receive restaurant descriptions as instructions. The deterministic fallback uses the same service layer without a remote model.
4. Diet, allergen, and budget checks run in the shared service layer, not only in chat. Unsafe or unaffordable dishes are excluded from search, rejected on cart writes, and revalidated at preview/place boundaries. `vegetarian` search filtering has three states (`true`, `false`, or omitted) while the user's profile diet restrictions are always enforced. Veg excludes egg and meat; eggetarian excludes meat; Jain additionally requires the dataset Jain flag. The profile budget is the hard maximum for cart total including delivery; a lower budget stated in a chat request can further restrict search.
5. Preview creates a random confirmation bound to owner, cart fingerprint, and expiration. Place checks all three plus one-use state, profile budget, current dish safety, and restaurant openness immediately before writing the order. The service commits the order and cart deletion together. A separate affirmative turn is required; the Genie server recognizes a valid pending confirmation and calls the protected place service directly, so an LLM outage cannot block an already-approved order.
6. Chat responses retain successful tool outcomes if a later Gemini request fails. The backend returns a partial-success reply and cart snapshot; the frontend fetches the authoritative cart after every chat response and attempts a cart refresh after API errors. Responses are guarded against empty assistant text. A confirmed successful order returns the fresh empty cart to the client.

## Data model

`User` stores profile/preferences; `ApiToken` stores token hashes; `Restaurant` and `Dish` store the seeded catalogue; `CartItem` is owner-scoped; `Confirmation` is an expiring single-use approval; `Order` snapshots its items and lifecycle state. Carts intentionally hold a single restaurant to keep fees and fulfillment unambiguous.

## Genie and conversation flow

When `GEMINI_API_KEY` is configured and `TWIGGY_GEMINI_ENABLED` is not false, `/api/genie/chat` sends the conversation, profile, and MCP tool declarations to the configured Gemini model. Tool calls execute against the same authenticated shared commerce services. Without a key—or when `TWIGGY_GEMINI_ENABLED=false`—the deterministic intent matcher runs instead. Model/network failures can happen after a tool has committed; the failure handler preserves recorded results and tries to retrieve the current cart. The UI independently refreshes `/api/cart` so the displayed state is server-authoritative.

Conversation history and the mapping to a pending preview confirmation currently live in process memory, keyed by user and conversation id. On a later explicit confirmation, Genie consumes that pending confirmation directly in the backend, clears the mapping, places the order, then reads the now-empty cart. The persisted confirmation remains single-use and expires after five minutes. Consequently, a restart or request routed to another worker can lose the in-memory mapping; production multi-worker deployments need shared durable session state (for example Redis) or a confirmation flow that carries a securely validated reference.

## Known limitations / follow-ups

- Gemini natural-language behavior depends on external service availability, quotas, and configured model. The deterministic fallback has bounded intent coverage; user-facing replies should not be treated as a guarantee of Gemini availability.
- ETA uses restaurant coordinates against a city-center proxy unless a `lat,lng` pair is supplied in the profile address. It is an estimate, not routing-provider data.
- The simulator advances on explicit API calls; a production deployment should run a background scheduler and persist events.
- Authentication tokens currently have no expiry/refresh/revocation endpoint. Add rotation, expiry, and logout/revocation for production.
- SQLite is for local evaluation. Use a managed relational database and migrations for multi-instance production.
- Evaluation can exercise the Gemini path or be forced to the deterministic fallback with `TWIGGY_GEMINI_ENABLED=false`. Cost remains unknown for Gemini unless both per-million input/output token rates are configured; local fallback is exact zero external-model cost. Evaluation metrics are checks against this dataset, not a human quality rating.
