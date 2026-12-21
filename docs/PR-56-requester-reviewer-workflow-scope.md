# PR scope: Requester–Reviewer workflow, ownership isolation, Manager/Admin integration

## Baseline
- Start from the latest `main`.
- This PR is a clean implementation; do not merge or cherry-pick the accumulated PR #55.
- Preserve existing production-like data and audit history. No destructive database reset or volume removal.

## 1. Shared upload review popup
- Show a selectable table after upload. Each row has a checkbox.
- Rows already confirmed/decided are not selectable for another initial decision.
- Display extracted fields in the details/decision area so Requester can inspect values before deciding.
- Keep original field names; do not translate or rename schema fields in the UI.

## 2. Requester decisions and routing
- Requester explicitly selects documents before applying a decision.
- **Confirm receipt**: extraction appears correct; route to Reviewer.
- **Invalid / unreadable extraction**: extraction has incorrect or uncertain fields; route to Reviewer for correction, not technical rejection.
- **Request supplement / resend**: wrong, replacement, or missing invoice; route for approval/return handling and require a reason.
- Decisions apply only to selected rows. Do not silently apply a decision to unselected documents.
- Technical intake failures (unsupported/invalid format, unrelated file, page limit, size limit, unreadable/corrupt file) are not routed to Reviewer. Show the specific reason in Job History and show not accepted in Document List.
- Allow deletion only for technically rejected/not-accepted uploads. Deletion must remove the corresponding database records and original file safely, with auditability and dependency checks. Never allow deletion of accepted/processed/reviewed documents.

## 3. Reviewer workflow
- Documents confirmed by Requester appear in **Ready for review**.
- Reviewer opens the popup, inspects source image and extracted fields, then confirms the invoice.
- Documents with extraction issues can be edited by Reviewer. After correction, Reviewer explicitly selects them and moves them to Ready for review.
- Reviewer confirmation routes documents to Engagement Manager approval.
- Preserve original evidence and record field corrections/history.

## 4. Manager and Admin
- Align Manager UI and APIs with approval/export responsibilities: approve, reject, or return with reason; approved documents become eligible for export.
- Align Admin UI and APIs with administration responsibilities: clients, tax entities, engagements, users, roles/permissions, and audit visibility.
- Integrate FE and BE with server-side authorization; hiding UI controls alone is not authorization.
- Export formats (CSV and Google Sheets) are downstream of Manager approval. Do not expose export before approval.

## 5. Ownership and data isolation
- Verify invoice ownership against the assigned Client/TaxEntity tax ID before persisting or exposing extracted content.
- If seller/buyer tax IDs establish that the invoice belongs to another company, reject before storing/exposing `page_text`, extracted fields, or document history to the receiving tenant.
- Do not create a visible document/list/history entry for cross-tenant ownership mismatch; return a safe, non-sensitive outcome.
- Do not bypass ownership checks. Do not use recipient text alone as proof of buyer ownership.

## 6. Acceptance criteria
- Multi-select and decision actions affect only selected, eligible rows.
- A completed initial decision cannot be accidentally repeated from the upload popup.
- Technical failures never enter Reviewer queues.
- Requester extraction errors can be corrected by Reviewer and then moved to Ready for review.
- Reviewer-confirmed documents reach Manager approval.
- Manager/Admin functions work end-to-end through authorized APIs.
- Cross-tenant invoices never expose page text or extracted data to the wrong Client/TaxEntity.
- Database deletion is restricted to not-accepted uploads and is transactionally safe.
- Backend tests, frontend build/tests, and end-to-end workflow tests pass.

## Implementation notes
- Treat upload outcome, current processing state, Requester decision, Reviewer decision, and Manager approval as distinct state dimensions.
- Prefer additive migrations and explicit state transitions.
- Add regression tests before changing OCR, parser, ownership, queue, and deletion behavior.


## 7. Document classification and type-aware validation
- The current structured parser recognizes explicit fee receipts as `fee_receipt` and explicit invoices as `invoice`.
- Documents without sufficient textual evidence are stored as `unknown`; they must not silently inherit the invoice schema.
- Unknown documents carry a blocking `document_type_identified` finding and remain in `needs_review` until a human handles them.
- Fee receipts use receipt-specific required fields (`receipt_number`, `issue_date`, `seller_name`, `gross_total`); invoice-only fields such as `invoice_number` and `invoice_series` are not required.
- Requester sees the detected type. An uncertain extraction can be sent to Reviewer with the INVALID / needs-correction decision; ACCEPT remains blocked by blocking validations or warnings.
- Adding additional document families requires an explicit parser/schema/validation/test set. Do not infer legal validity from text classification alone.
