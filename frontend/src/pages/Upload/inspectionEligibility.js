// These are UI guards, not replacements for the Backend triage authorization.
const READY_RUNS = new Set(["succeeded", "needs_review"]);
const LOCKED_REVIEWS = new Set(["WAITING_MANAGER_APPROVAL", "APPROVED", "SUPERSEDED"]);
const STOP_POLLING_DOCUMENTS = new Set(["quarantined", "rejected", "failed", "approved", "superseded"]);

export function ownsAcceptedSubmission(item, userId) {
  return Boolean(userId && item?.document_id && item.outcome === "accepted" &&
    item.uploaded_by === userId);
}

export function hasStructuredFields(state) {
  return (state?.fields || []).some((field) => field.field_name !== "page_text");
}

export function hasInspectableType(state) {
  const type = state?.document_type;
  if (typeof type === "string" && type.trim()) {
    return type.trim().toLowerCase() !== "unknown";
  }
  // XML uses a schema parser. Current Backend save_xml_result does not set
  // metadata.document_type. Permit inspection of actual XML fields without
  // inventing a classification or treating missing PDF/OCR type as known.
  return (state?.fields || []).some((field) =>
    field.field_name !== "page_text" && field.extraction_method === "xml");
}

export function canSelectInspection(item, state, userId, hasScope) {
  return Boolean(hasScope && ownsAcceptedSubmission(item, userId) &&
    state && state.document_id === item.document_id && !state.unavailable &&
    !state.triage_decision && !LOCKED_REVIEWS.has(state.review_status) &&
    state.status !== "quarantined" && READY_RUNS.has(state.extraction_status) &&
    hasInspectableType(state) && hasStructuredFields(state));
}

export function canAcceptInspection(state) {
  return Boolean(state?.extraction_status === "succeeded" &&
    Array.isArray(state.blocking) && state.blocking.length === 0 &&
    Array.isArray(state.warnings) && state.warnings.length === 0);
}

// INVALID is the Requester's explicit route for extracted data that needs
// human correction. Backend permits succeeded/needs_review runs with fields;
// unlike ACCEPT, validation blockers/warnings must not disable this route.
export function canMarkInvalid(state) {
  return Boolean(READY_RUNS.has(state?.extraction_status) &&
    hasStructuredFields(state));
}

export function shouldPollInspection(item, state, userId) {
  if (!ownsAcceptedSubmission(item, userId)) return false;
  if ([401, 403, 404].includes(state?.unavailableStatus) ||
      state?.triage_decision || LOCKED_REVIEWS.has(state?.review_status) ||
      STOP_POLLING_DOCUMENTS.has(state?.status)) return false;
  return !state?.extraction_status ||
    ["received", "queued", "running", "processing", "needs_ocr"].includes(state.extraction_status);
}
