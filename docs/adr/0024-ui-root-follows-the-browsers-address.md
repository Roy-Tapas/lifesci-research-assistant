# 0024: The UI page's root follows the browser's address

## Status

Accepted

## Date

2026-12-26

## Context

Opening the private UI with `gcloud run services proxy lifesci-ui --port 8099` showed "Connection to the server was lost", missing styling and "- of 5" in the allowance line.

- Gradio writes the page's own address (`root`) into its config from the request's `Host` (or `X-Forwarded-Host`) header. The proxy forwards `Host: lifesci-ui-...run.app`, and the page fetched through it contained `"root":"https://lifesci-ui-HASH-uc.a.run.app"`.
- The browser then sent the queue join, the event stream, the heartbeat and `theme.css` to that address instead of `localhost:8099`. They are cross-origin (blocked by `connect-src 'self'`) and carry no login.
- Reproduced in Chrome with a fake proxy that rewrites `Host` (`scripts/ui_browser_check.py`): 28 failed requests to the rewritten host, "- of 5", no answer.
- The same page, assets and `/ui/state` fetched through the real proxy all returned 200, and the UI log held no error from the browser's requests, so the server side was healthy.
- Ruled out: session affinity and several instances (no second instance involved; but see Risks), Secure cookies (the cookie is sent), allowed-host checks, the CSP (it only blocked the wrong-host calls), request timeouts (300 s) and the UI's call to the API (`/ui/state` and the allowance call are fine once the root is right).
- Pinning `window.gradio_config.root` from a script in the page head did not help; Gradio's client builds its own config.

## Options considered

- Trust `X-Forwarded-Host`: lets any caller choose where the page sends its requests. Rejected.
- Configure a public origin: the proxy address (`localhost:<port>`) is not known to the server.
- Empty `root` in the page and in `/config` (chosen): the browser resolves every URL against the address it opened.

## Decision

`RelativeRootMiddleware` in `ui/web.py` empties `root` in `GET /` and `GET /config` (it asks the app for uncompressed bodies on those two small responses; streams are untouched). The CSP stays unchanged.

## Consequences

### Positive

Works through `gcloud run services proxy`, at the run.app address and in Compose, with no setting and no trusted header. A real-browser check (`scripts/ui_browser_check.py`, with and without a fake proxy) covers styling, the allowance and a streamed answer.

### Negative

Gradio code that needs an absolute `root` (embedding the app in another site) would not work; we do not do that.

### Risks

The `ui` service could run 2 instances with session affinity off. Gradio's queue keeps a session's state in one instance, so a join and its event stream landing on different instances would give a "connection lost" under load. This was not the cause of the proxy failure (one user, scale to zero), but it is a real risk, so it is closed here:

- `ui_max_instances` now defaults to 1 and its validation allows only 1 (`infra/terraform/variables.tf`). Nothing else sets it: no `.tfvars` file, script or document does.
- The UI's concurrency goes from 40 to 120 (`services.tf`; Cloud Run allows up to 1000). A page holds one heartbeat stream while idle and a second while it waits for an answer (measured in Chrome), so 50 pages need at most about 100 requests at once plus assets. At 40 the 41st request would queue or fail.
- Questions in flight are limited elsewhere: Gradio's own limit (40 per instance) and the agent (3 instances at concurrency 1, so 3 runs at once). One instance is enough for that.
- One instance means a restart or deploy drops open pages' queues; visitors reload. Accepted for a demo. If the UI ever needs two instances, turn session affinity on first and write a new ADR.

### Addendum, 2026-12-26: a query string on the page address

With `root` empty, Gradio's client builds every request address from the whole page address, so a shared link with a query string (`/?utm_source=x`, `/?fbclid=y`) produced `/?utm_source=x/gradio_api/queue/join` (405) and every panel showed an error. Found while checking the new notice in a real browser; it would have hit public visitors who arrive from a shared link. A page script cannot fix it: Gradio starts its first requests (the heartbeat) about 40 ms before it runs the scripts given in `head`. `StripQueryMiddleware` therefore redirects a `GET` or `HEAD` of `/` that has a query string to `/` (303). The page uses no query string; Gradio's own requests, other paths and `POST`s are not touched. A browser keeps the `#k=...` fragment (a recruiter key) across the redirect. `scripts/ui_browser_check.py` checks it in a real browser, direct and through the fake proxy; `?__theme=dark` no longer works, which nobody uses.
