# ui

Gradio page for LifeSci Research Intelligence ([ADR 0017](../../docs/adr/0017-gradio-ui-thin-client.md)), mounted in a small FastAPI app that sets the signed visitor cookie, checks Cloudflare Turnstile and redeems recruiter links ([ADR 0019](../../docs/adr/0019-public-access-without-login.md)). It is a thin client: it only calls the API over HTTP.

Run (the API must be up with `API_LOCAL_IDENTITY=1`):

    uv run ui

Local mode (the default off Cloud Run, or `UI_LOCAL_MODE=1`) needs no keys and shows no Turnstile. It is refused on Cloud Run. Production (`UI_LOCAL_MODE=0`) needs `VISITOR_ASSERTION_KEY` (the same value as the API), `UI_SECRET`, `TURNSTILE_SITE_KEY` and `TURNSTILE_SECRET`, and does not start without them.

Settings: `API_URL` (default `http://127.0.0.1:8000`), `UI_HOST`, `UI_PORT` (default 7860), `UI_TRUSTED_PROXY_HOPS` (proxies that append to `X-Forwarded-For`; default 0 locally, 1 in production).

Human check failures are never silent. `POST /ui/human` answers `{"ok": false, "reason": "<code>"}` and the page shows that code in a red box (bottom left). The server logs the same code and nothing else (`"event":"human check refused","code":"..."`). Codes: `origin`, `no-visitor-cookie`, `rate-limited`, `too-large`, `bad-request`, `verifier-error`, `empty-token`, `token-too-long`, `unreachable` (the UI could not reach Cloudflare), `bad-response`, `rejected`, or Cloudflare's own first error code (`invalid-input-secret`, `timeout-or-duplicate`, ...). The same-origin check on the `/ui/` POST routes uses the browser's `Sec-Fetch-Site` header when present, so it holds behind a proxy that rewrites `Host` (`gcloud run services proxy`).
