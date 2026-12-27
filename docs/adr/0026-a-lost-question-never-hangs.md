# 0026: A question is never lost silently, and one that never started is not counted

## Status

Accepted

## Date

2026-12-26

## Context

At 20:14 UTC on 26 December 2026 a question was sent from the private release (`lifesci-ui-00008-fk9`, opened with `gcloud run services proxy`). Every panel showed a loading timer past 67 seconds, the question never appeared in the chat and Status said "Nothing running". After a reload the daily limit message came back, so the question had been counted.

What the read-only checks of the logs and metrics show (no change was made to Google Cloud):

| Time (UTC) | What happened |
|---|---|
| 20:12:46 | UI instance `891e0f21` starts (cold start, page load) |
| 20:13:59 | A second UI instance, `bb94a7a3`, starts, although `maxScale` is 1 |
| 20:14:15 | `bb94a7a3` is ready |
| 20:14:17 | The API accepts the question and counts it (`question accepted`, run `068e1088`) |
| 20:14:18 | `bb94a7a3` logs `run started` |
| 20:14:19 to 20:14:49 | The agent cold-starts; the run takes 45 s |
| 20:15:02 | The API records the run as finished (`abstained`) |
| 20:15:06 | `bb94a7a3` logs `run finished` |
| 20:18:14 to 20:24:16 | Instance `891e0f21` logs four `Truncated response body` warnings: long streams cut at Cloud Run's 300 s request limit. One ends at 20:19:18, exactly 300 s after 20:14:18 |
| 20:16:10 | The next question is refused with `visitor_limit` |

The run was created, ran and finished. The UI handler on `bb94a7a3` completed it. The page was listening on `891e0f21`. Cloud Run's metric `instance_count` shows two active UI instances at 20:15.

Gradio sends a question in two requests: `POST /gradio_api/queue/join`, then a long-lived `GET /gradio_api/queue/data` stream that carries every update to the browser. Both must reach the same instance, because the queue lives in its memory. With `sessionAffinity: false` Cloud Run balances each request by itself, and for a moment there were two instances. The join landed on one and the stream on the other. Nothing in the page could tell: it saw loading timers and no data. ADR 0024 had named this as a risk ("one instance is enough") and asked for session affinity if it ever happened.

Not the cause: the Enter key. In a real browser with fake servers, Enter and the send button behave the same in every case tried: right after page load, after a UI restart, during the Turnstile hold, with a slow API start and with a dropped connection (`scripts/ui_lost_question_check.py`). Both fail in the same way when the join and the stream are split.

Public visitors can hit this without the proxy. The split is between Cloud Run instances, not the proxy: any browser talking to the run.app address is balanced the same way. It needs two instances at once, which happens around cold starts and replacements, so it is rare but real.

Three more things were found in the code:

- The UI's HTTP client had no read timeout, so a stuck stream had no end.
- The page kept a conversation only in browser memory. After a reload the answer a finished run produced was stored by the API but could not be shown.
- A question that was accepted and screened but never streamed (nothing ever opened its events) was counted for good: the sweep treated it as "the visitor left".

## Options considered

- **Session affinity only.** Fixes the cause for most cases. Cloud Run documents it as best effort, so it can fail again, and it does nothing for a connection that drops.
- **A second layer in the page and the handler only.** Makes every failure visible and recoverable, but leaves the cause in place.
- **Replace Gradio's queue.** Too large a change for a demo.
- **Refund every question that has no answer.** Opens a way around the limits: send, never listen, get it back.

## Decision

Both layers, and a bounded refund.

1. **Session affinity on for the `ui` service** (`session_affinity = each.key == "ui"` in `infra/terraform/services.tf`). `ui_max_instances` stays 1. This is a change to the Terraform file only; it takes effect when the owner applies it.
2. **The page shows the question at once.** When a question is sent, a small script puts the question in the chat and a progress line in Status ("Sending your question... 3 s") without waiting for the server's first update, and removes them when that update arrives. It sees the server's update by the question box being switched off. If nothing arrives in 20 s it says: "We lost the connection to your question. It may still be running: reload this page in a minute and the answer will be here if it finished." If the answer is not in after 215 s it says the page stopped waiting. A late update takes the message away.
3. **The handler's wait ends.** The API client has a read timeout (90 s for a call, 90 s of silence on a stream) and the handler stops waiting for the run after 200 s (`RUN_DEADLINE`), below Cloud Run's 300 s. Both end in a "timeout" message with the same advice: reload in a minute.
4. **A reload shows the answer.** The page asks the API for the visitor's latest conversation (`GET /v1/sessions/latest`, own data only, last 60 minutes) and shows it, with the citations and limitations of the last answer, and continues that session. A question with no stored answer is shown with a note.
5. **A question whose run never started is given back, under a cap.** When the sweep finds a screened run that is still queued after `abandon_after_seconds` (600 s), nobody ever claimed it: no run started. Its question is refunded like a blocked answer: at most `refund_blocked_max` (2) a day per visitor or link, a count shared with blocked-answer refunds. Beyond that the question stays counted. A run that was claimed and then abandoned did start and stays counted. The cost stays in the spend cap in every case. No migration: the existing `refunds_blocked` counter and the `system_error` label are used.

6. **Status says what is true.** After any refusal Status shows "Not started: <reason>" and after a failure later in the run it keeps the lines so far and adds "Stopped: <reason>". It never says "Waiting for the run to start" for a run that did not start. The reason is one short fixed phrase for every API reason code and every failure the page itself can raise (see ADR 0019, "Status panel wording").

## Consequences

### Positive

- A lost wait ends, in words, within 20 s, and the answer is there after a reload if the run finished.
- A question that never started is not held against the visitor, and the refund cannot be used to get past the limits (at most 2 a day, as for blocked answers).
- The cause is addressed at its source and the symptoms are handled for the cases affinity cannot cover.

### Negative

- The refund waits for the sweep (10 minutes after the question), so a visitor who is stuck at the limit right after a lost question may need to wait. A reload does not start a lost run.
- A reload shows the latest conversation of the last 60 minutes, not an empty page. Earlier questions of that session are shown too.
- A restored answer from a run that is still going shows only the question, with a note.

### Risks

- Affinity is best effort and the cookie is set by Cloud Run: a browser that blocks it still gets balanced. The page-side layers cover that case.
- The page script puts two elements into Gradio's DOM. They are removed on the first real update and tested in a real browser (`scripts/ui_lost_question_check.py`); a Gradio upgrade should rerun that check.
- The refund is shared with the blocked-answer refund. A visitor whose lost question uses the allowance will not get a blocked answer refunded the same day. That is the safe direction.

## Evidence (fill in later)

- Logs and metrics above, read on 26 December 2026 with `gcloud logging read` and the Monitoring API (read-only).
- `scripts/ui_lost_question_check.py` (real Chrome, fake servers): the old page leaves the question out and Status on "Nothing running" in the split case; the new page shows the question in under a second, shows progress, ends the wait with a message and shows the answer after a reload.
- Tests: `apps/api/tests/test_budgets.py` (unstarted refund and its cap), `apps/api/tests/test_latest_session.py`, `apps/ui/tests/test_lost_question.py`, `apps/ui/tests/test_pending.py`, `deploy/tests/test_cloud_files.py`.
- After the next deploy: confirm in the Cloud Run console that `lifesci-ui` has session affinity on, and watch `instance_count` for two active UI instances.

## Revisit when

- Two UI instances are seen again with affinity on.
- The UI needs more than one instance (then the queue should not live in memory).
- Gradio is upgraded (rerun the browser check).
