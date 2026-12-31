# Fast apply is a send authorization given in advance, for one application

ADR 0003 asks for final validation before every send authorization. For some offers the candidate already knows they want to apply and do not want to wait at each gate. With **fast apply**, chosen on the offer instead of « Intéressé », they give the send authorization in advance, for that one application only. applAI then passes that application's gates on its own, with actor `fast_apply`, while it is **clean**:

- no answer has a judge warning, and none is `missing` or `rejected`; `opening_from_offer` alone does not count (amended on 29 December 2026): with no company fact stored, the letter has nothing to correct;
- the CV photo is decided (`cv_photo` is `with` or `without`) and `cv_warning` is null at the review gate;
- the Review found no problem of any severity;
- every required field is filled and every file attached;
- no stage error is outstanding, and no supervision of the application is `blocked` or `handed_over`;
- at the form gate, the check of the candidate's mailbox made just before that Review ended and found no company contact, sure or only possible (amended on 31 December 2026). A check that failed or did not run stops it as well, a mailbox not set up included; an earlier check that found nothing never counts, while a contact it found does.

The rules:

- **It stops at the first problem.** A single error or missing piece of information stops it at the gate it reached: the application waits there for the candidate like any other, with `send_authorized_at` null and a `fast_apply_stopped` code saying why (`judge_warning`, `answer_missing`, `cv_photo`, `cv_warning`, `review_problem`, `required_empty`, `stage_error`, `handed_over`, `fill_again`, `company_contact`, `contact_not_checked`). Nothing is sent. The page words the code in its translation files.
- **It ends after its first stop.** Every later gate of that application is the candidate's.
- **It passes every answers gate**, a later page's (`answers_checked -> form_captured -> drafted`) under the same conditions as the first. Passing an answers gate sets the pending answers and the pending CV changes to `accepted`, with no label.
- **A fill again ends it**, with the code `fill_again`: the candidate may have edited the tab by hand, so the send is theirs to authorize. So does the candidate taking the form over in its tab, with the code `taken_over` ([ADR 0023](0023-the-candidate-takes-over-a-form-an-agent-filled.md)).
- **Gates it passes are recorded** in `state_changes` with actor `fast_apply`. They create no labels, so they do not count in correction rates (ADR 0004).
- **The candidate turns it off** (`DELETE /api/applications/{id}/fast-apply`) at any time before the send is queued. Once the application is `validated` with `send_authorized_at` set, or sent, it answers 409: no route takes a send authorization back.
- **The demo refuses it** with a 403, as it refuses every send (ADR 0007).
- A send that fails records `send_error`, clears `send_authorized_at` and is never retried on its own, as for any send. Every send, fast apply or not, is written back to Notion (ADR 0006).

The submit lock in the page (ADR 0011) and the absence of any sending tool for agents (ADR 0003) are unchanged: applAI sends, after the authorization, as for any application.

## Considered options

- **Autosend for every application.** Rejected here: it stays earned by the full-application level (ADR 0004).
- **Fast apply carries on past a stop once the candidate passes that gate.** Rejected: after a problem, the candidate has seen the application and decides the rest.
- **Fast apply passes a gate with a minor warning.** Rejected: a single error means nothing is sent.

## Consequences

- Each application records `fast_apply_at` (when it was turned on) and `fast_apply_stopped`.
- A clean fast-apply application can be sent without the candidate opening it; what was sent shows on the existing sent-application screen.
