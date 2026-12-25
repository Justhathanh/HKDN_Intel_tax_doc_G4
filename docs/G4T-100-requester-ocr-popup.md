# G4T-100 — Requester OCR Review Popup

Base: Sprint 5 regression fix, commit `9de44e5`.

## Contract and scope

- Keep the original modal and preview pipeline (PDF, JPEG, PNG, XML).
- Read the authenticated `GET /documents/{id}/review`: fields, their raw/normalized/effective values, status, confidence, and validations joined by extracted_field_id. Confidence comes from each field, and the low-confidence indicator comes from the Backend validation. No inferred type or classifier score.
- Preserve Requester scope and selection eligibility; no editing extracted values, no upload mutation, no change to routing, no browser storage for persisted notes.
- On checking "Ghi chú trường sai", select just the open document and set the decision to INVALID. Notes use exact field_name (duplicate names share one note); page_text remains read-only. Each nonblank note is limited to 500 characters, at most 100 fields.
- Submit with the current authorized POST /batches/{batch_id}/documents/{document_id}/triage contract, body decision INVALID and field_issues. Backend persists decision and triage_reason and routes to NEEDS_CORRECTION. It does not offer a separate Requester draft-save endpoint. Before POST, notes are only in memory and explicitly labeled unsaved.
- The processed list retains access to triaged documents; reopen from /documents, or select an already processed receipt in the modal. Show the stored triage_reason verbatim with actor/time; do not reconstruct field issues from ambiguous multiline text.

## Tests

From frontend:

```
node --test tests/classification.test.mjs tests/inspectionEligibility.test.mjs tests/originalPreview.test.mjs tests/requesterOcrReview.test.mjs
npm.cmd run build
```

Backend integration test added to tests/test_review_workflow.py:
test_requester_field_notes_persist_without_changing_source_or_raw_extraction.
Run with the repository's existing Backend pytest test environment and test database; not with production data.

## Manual E2E acceptance

1. Sign in as a Requester, upload supported XML/PDF/image fixtures belonging to the selected company; confirm source preview and extraction side by side.
2. Open a completed structured extraction (including needs_review if eligible). Compare field names, original/normalized/effective values and confidence with the review API; verify a missing/low-confidence example is clearly identified and its actual validation appears at the corresponding field.
3. Mark an actual incorrect field, fill its note, and confirm the correct document is checked. Without a note, INVALID cannot submit. Use "Đến quyết định tiếp nhận" or scroll to the decision.
4. Select Sai dữ liệu and click Chuyển sang Reviewer · Cần chỉnh sửa. Confirm the success message and saved note, actor, time in the processed document. Do not expect ACCEPT for low-confidence blocked fixtures.
5. Reload browser, go to Danh sách chứng từ, select Xem for the same file. Confirm the exact stored note remains visible and no duplicate triage is allowed.
6. In Reviewer account, check Cần chỉnh sửa for the same document; confirm the saved triage metadata through the review API. Compare original bytes and raw extraction using the backend regression test.
7. Confirm a different Requester cannot read or write the document, and normal ACCEPT routing remains unchanged.

## Known limits

The existing review API does not expose classification confidence separately. The UI labels field-level OCR confidence only. There is no standalone durable unsent-note draft API; saved notes survive reload only after successful INVALID triage. Requester does not modify OCR or original file. Full Backend and browser regression must be run in the actual integrated environment.

## Integration verification - 2026-12-25

- Frontend unit tests: 43/43 passed.
- Production build: passed.
- Requester field notes persisted after browser reload.
- Reviewer API confirmed saved INVALID decision and field note.
- Extraction needs_review currently routes to PROCESSING_ERROR.
- Queue routing requires Backend coordination.
- Automated Backend integration test added but not yet executed.
