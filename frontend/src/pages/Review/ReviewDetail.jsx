import { resolveStatusLabel } from "../../constants/statusLabels.js";

import React, { useEffect, useState } from "react";
import { resolveFieldLabel, resolveDocumentFieldLabel, isApplicableDocumentField } from "../../constants/fieldLabels.js";
import { useConfirm } from "../../components/ConfirmationProvider";

import {
  resolveValidationLabel,
  resolveValidationStatus,
  describeValidationDetails,
} from "../../constants/validationLabels.js";
import {
  getDocumentReview,
  getDocumentOriginal,
  getDocumentJobs,
  updateReviewField,
  submitReview,
  REVIEW_OUTCOMES,
} from "../../services/reviewService";
import { changeLabel, collisionText, formatTime, isNote, reviewStatusLabel } from "./workflowLabels";

function errorMessage(error) {
  return error.message || "Không thể thực hiện thao tác.";
}

export function OriginalPreview({ document }) {
  const [url, setUrl] = useState("");
  const [xml, setXml] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [zoom, setZoom] = useState(100);

  const declaredMime = String(document.mime_type || "").toLowerCase().split(";")[0].trim();
  const extensionMime =
    /\.pdf$/i.test(document.file_name || "") ? "application/pdf" :
    /\.jpe?g$/i.test(document.file_name || "") ? "image/jpeg" :
    /\.png$/i.test(document.file_name || "") ? "image/png" :
    /\.webp$/i.test(document.file_name || "") ? "image/webp" :
    /\.xml$/i.test(document.file_name || "") ? "application/xml" : "";
  const supportedMimes = ["application/pdf", "image/jpeg", "image/png", "image/webp", "application/xml", "text/xml"];
  const mime = supportedMimes.includes(declaredMime) ? declaredMime : extensionMime;
  const isPdf = mime === "application/pdf";
  const isImage = ["image/jpeg", "image/png", "image/webp"].includes(mime);
  const isXml = mime.includes("xml");

  useEffect(() => {
    const controller = new AbortController();
    let objectUrl = "";
    let active = true;

    async function loadOriginal() {
      setLoading(true);
      setError("");
      setUrl("");
      setXml("");

      try {
        const blob = await getDocumentOriginal(
          document.document_id,
          controller.signal
        );

        if (!active) return;

        if (isXml) {
          const content = await blob.text();

          if (active) setXml(content);
        } else if (isPdf || isImage) {
          objectUrl = URL.createObjectURL(
            new Blob([blob], { type: mime })
          );

          setUrl(objectUrl);
        } else {
          setError("Định dạng chưa hỗ trợ xem trước.");
        }
      } catch (err) {
        if (active && err.name !== "AbortError") {
          setError(errorMessage(err));
        }
      } finally {
        if (active) setLoading(false);
      }
    }

    loadOriginal();

    return () => {
      active = false;
      controller.abort();

      if (objectUrl) {
        URL.revokeObjectURL(objectUrl);
      }
    };
  }, [document.document_id, mime, isPdf, isImage, isXml]);

  return (
    <div className="review-original">
      <h3>Chứng từ gốc</h3>
      <p>{document.file_name}</p>

      {loading && <p>Đang tải chứng từ...</p>}

      {error && (
        <div className="review-error">{error}</div>
      )}

      {isPdf && url && (
        <iframe
          title="Chứng từ PDF gốc"
          src={url}
          className="review-pdf"
          width="100%"
          height="650"
        />
      )}

      {isImage && url && (
        <>
          <div className="review-zoom">
            <button
              className="secondary"
              disabled={zoom <= 50}
              onClick={() => setZoom((v) => v - 25)}
            >
              -
            </button>

            <span>{zoom}%</span>

            <button
              className="secondary"
              disabled={zoom >= 250}
              onClick={() => setZoom((v) => v + 25)}
            >
              +
            </button>
          </div>

          <div className="review-image-wrapper">
            <img
              src={url}
              alt={document.file_name}
              style={{
                width: `${zoom}%`,
                maxWidth: "none",
              }}
            />
          </div>
        </>
      )}

      {isXml && !loading && !error && (
        <pre className="review-xml">{xml}</pre>
      )}
    </div>
  );
}

// Hóa đơn trùng định danh: chỉ báo, không tự chọn hay ghi đè chứng từ nào.
export function IdentityCollisions({ items }) {
  if (!items?.length) return null;

  return (
    <div className="review-warning" role="note">
      <strong>
        Trùng MST người bán, ký hiệu và số hóa đơn với {items.length} chứng từ khác:
      </strong>
      <ul>
        {items.map((item, index) => (
          <li key={item.document_id || index}>{collisionText(item)}</li>
        ))}
      </ul>
    </div>
  );
}

// Lịch sử: mỗi lần sửa có giá trị cũ/mới, người sửa, lý do và thời điểm; ghi chú thì chỉ có nội dung.
export function ChangeHistory({ changes }) {
  if (!changes?.length) return <p>Chưa có lịch sử chỉnh sửa.</p>;

  return changes.map((change) => (
    <div key={change.id} className="review-field">
      <strong>{changeLabel(change)}</strong>

      {!isNote(change) && (
        <p>
          {change.old_value ?? "—"}
          {" → "}
          {change.new_value ?? "—"}
        </p>
      )}

      <p>{isNote(change) ? "Nội dung" : "Lý do"}: {change.reason}</p>
      <p>Người thực hiện: {change.actor}</p>
      <p>{formatTime(change.created_at)}</p>
    </div>
  ));
}

function FieldEditor({
  field,
  documentType,
  validations,
  disabled,
  onSave,
}) {
  const [value, setValue] = useState(
    field.effective_value ?? ""
  );

  const [reason, setReason] = useState("");

  useEffect(() => {
    setValue(field.effective_value ?? "");
    setReason("");
  }, [
    field.id,
    field.effective_value,
    field.corrected_at,
  ]);

  const missing = !String(
    field.effective_value ?? ""
  ).trim();

  // Trường OCR cần xem lại: cho Reviewer xác nhận giá trị đúng mà không phải sửa khác đi.
  const needsConfirm =
    !missing &&
    field.corrected_value == null &&
    ["needs_review", "conflict"].includes(field.field_status);

  // Ngưỡng cảnh báo UI tạm thời: 80%.
  const lowConfidence =
    field.confidence != null &&
    field.confidence < 0.8;

  const fieldValidations = validations.filter(
    (item) => item.extracted_field_id === field.id
  );

  return (
    <div
      className={
        missing || lowConfidence
          ? "review-field flagged"
          : "review-field"
      }
    >
      <h4 title={field.field_name}>{resolveDocumentFieldLabel(field.field_name, documentType)}</h4>

      <p>
        Trạng thái: {resolveStatusLabel(field.field_status)}
      </p>

      <p>
        Confidence:{" "}
        {field.confidence == null
          ? "Chưa có"
          : `${(field.confidence * 100).toFixed(1)}%`}
      </p>

      {missing && <p>⚠ Thiếu dữ liệu</p>}

      {lowConfidence && (
        <p>⚠ Độ tin cậy thấp</p>
      )}

      <p>
        OCR gốc: {field.raw_value ?? "—"}
      </p>

      <p>
        Đã chuẩn hóa: {field.normalized_value ?? "—"}
      </p>

      <p>
        Đã chỉnh sửa: {field.corrected_value ?? "—"}
      </p>

      {field.corrected_by && (
        <p>
          Người sửa: {field.corrected_by}
          {" | "}
          {field.corrected_at
            ? new Date(
                field.corrected_at
              ).toLocaleString("vi-VN")
            : ""}
        </p>
      )}

      <label>
        Giá trị hiệu chỉnh
        <input
          value={value}
          maxLength={2000}
          disabled={disabled}
          onChange={(event) =>
            setValue(event.target.value)
          }
        />
      </label>

      <label>
        <span>Lý do chỉnh sửa<span className="required-marker"> (*)</span></span>
        <textarea
          value={reason}
          maxLength={1000}
          disabled={disabled}
          required
          placeholder="Nhập lý do..."
          onChange={(event) =>
            setReason(event.target.value)
          }
        />
      </label>

      <div className="review-field-actions">
        <button
          disabled={
            disabled ||
            !reason.trim() ||
            (value === (field.effective_value ?? "") && !needsConfirm)
          }
          onClick={async () => {
            const saved = await onSave(
              field.id,
              value,
              reason.trim()
            );

            if (saved) setReason("");
          }}
        >
          Lưu nháp
        </button>

        {field.corrected_value != null && (
          <button
            className="secondary"
            disabled={disabled || !reason.trim()}
            onClick={async () => {
              const saved = await onSave(
                field.id,
                null,
                reason.trim()
              );

              if (saved) setReason("");
            }}
          >
            Khôi phục giá trị trích xuất
          </button>
        )}
      </div>

      {fieldValidations.map((item) => (
        <p key={item.id}>
          <span title={item.rule_code}>
            {resolveValidationLabel(item.rule_code)}
          </span>
          {": "}
          {resolveValidationStatus(item.status)}
          {" — "}
          {item.message || ""}
        </p>
      ))}
    </div>
  );
}

export default function ReviewDetail({
  document,
  onClose,
  onUpdated,
}) {
  const confirmAction = useConfirm();
  const documentId = document.document_id;

  const [detail, setDetail] = useState(null);
  const [jobs, setJobs] = useState(null);
  const [jobError, setJobError] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [note, setNote] = useState("");

  useEffect(() => {
    let active = true;

    async function loadDetail() {
      setLoading(true);
      setError("");
      setDetail(null);
      setJobs(null);
      setJobError("");

      try {
        const result = await getDocumentReview(documentId);

        if (!active) return;

        if (result.document_id !== documentId) {
          throw new Error("Sai mã chứng từ.");
        }

        setDetail(result);

        if (result.review_queue === "PROCESSING_ERROR") {
          try {
            const jobResult =
              await getDocumentJobs(documentId);

            if (active) setJobs(jobResult);
          } catch (err) {
            if (active) setJobError(errorMessage(err));
          }
        }
      } catch (err) {
        if (active) setError(errorMessage(err));
      } finally {
        if (active) setLoading(false);
      }
    }

    loadDetail();

    return () => {
      active = false;
    };
  }, [documentId]);

  async function handleSave(fieldId, value, reason) {
    if (busy || !reason.trim()) return false;
    const confirmed = await confirmAction({
      title: "Xác nhận cập nhật dữ liệu",
      message: "Lưu giá trị chỉnh sửa và cập nhật kết quả kiểm tra cho chứng từ này?",
      confirmText: "Lưu chỉnh sửa",
    });
    if (!confirmed) return false;

    setBusy(true);
    setError("");
    setMessage("");

    try {
      const result = await updateReviewField(
        documentId,
        fieldId,
        value,
        reason
      );

      if (result.document_id !== documentId) {
        throw new Error("Sai mã chứng từ.");
      }

      setDetail(result);
      setMessage(
        "Đã lưu chỉnh sửa và cập nhật validation."
      );

      return true;
    } catch (err) {
      setError(errorMessage(err));
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function handleSubmit(outcome) {
    if (busy || !detail) return;

    if (
      outcome === REVIEW_OUTCOMES.REVIEWED &&
      !detail.can_submit_to_manager
    ) {
      setError("Chứng từ chưa đủ điều kiện gửi Manager.");
      return;
    }

    if (!note.trim()) {
      setError("Vui lòng nhập ghi chú hoặc lý do xử lý.");
      return;
    }

    const confirmed = await confirmAction({
      title: "Xác nhận gửi kết quả kiểm duyệt",
      message: "Bạn có chắc muốn gửi kết quả kiểm duyệt này không?",
      confirmText: "Gửi kết quả",
    });
    if (!confirmed) return;

    setBusy(true);
    setError("");
    setMessage("");

    try {
      const result = await submitReview(
        documentId,
        outcome,
        note.trim()
      );

      if (result.document_id !== documentId) {
        throw new Error("Sai mã chứng từ.");
      }

      setDetail(result);
      onUpdated();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  const processingError =
    detail?.review_queue === "PROCESSING_ERROR";
  const managerReturnNote = [...(detail?.changes || [])].reverse()
    .find((change) => change.field_name === "__manager_note__")?.reason;

  const reviewable = [
    "READY_FOR_REVIEW",
    "NEEDS_CORRECTION",
  ].includes(detail?.review_queue);

  return (
    <section className="review-panel review-detail">
      <div className="review-heading">
        <div>
          <h2>Chi tiết kiểm duyệt</h2>
          <p>{document.file_name}</p>
          <small>Document ID: {documentId}</small>
        </div>

        <button
          className="secondary"
          disabled={busy}
          onClick={onClose}
        >
          Đóng
        </button>
      </div>

      {error && (
        <div className="review-error" role="alert">
          {error}
        </div>
      )}

      {message && (
        <div className="review-success" role="status">
          {message}
        </div>
      )}

      {loading && <p>Đang tải dữ liệu kiểm duyệt...</p>}

      {detail && (
        <>
          <p>
            Hàng đợi: {resolveStatusLabel(detail.review_queue, "—")}
            {" | "}
            Trạng thái: {reviewStatusLabel(detail.review_status || "NONE")}
            {detail.data_version && (
              <>
                {" | "}
                Phiên bản dữ liệu:{" "}
                <code title={detail.data_version}>{detail.data_version.slice(0, 12)}</code>
              </>
            )}
          </p>
          <IdentityCollisions items={detail.identity_collisions} />
          {detail.triage_reason && (
    <div className="review-warning">
        <strong>Ghi chú từ Requester:</strong>
        <p style={{ whiteSpace: "pre-wrap" }}>
            {detail.triage_reason}
        </p>
        <small>
            Người kiểm tra: {detail.triage_by || "—"}
            {" | "}
            {formatTime(detail.triage_at)}
        </small>
    </div>
)}
{managerReturnNote && (
            <div className="review-warning">
              <strong>Lý do Manager trả về:</strong> {managerReturnNote}
            </div>
          )}

          <div className="review-split">
            <OriginalPreview
              key={documentId}
              document={document}
            />

            <div className="review-extracted">
              <h3>Dữ liệu trích xuất</h3>

              <p>
                Kết quả kiểm tra dữ liệu:{" "}
                {resolveValidationStatus(detail.document_verdict)}
              </p>

              {detail.blocking.map((item, index) => (
                <div
                  key={index}
                  className="review-error"
                >
                  Lỗi cần xử lý: {resolveValidationLabel(item)}
                </div>
              ))}

              {detail.warnings.map((item, index) => (
                <div
                  key={index}
                  className="review-warning"
                >
                  Cảnh báo: {resolveValidationLabel(item)}
                </div>
              ))}

              {processingError && (
                <div className="review-error">
                  Chứng từ bị lỗi xử lý. Không chỉnh sửa
                  field trong queue này.
                </div>
              )}

              {jobError && (
                <p className="review-error">{jobError}</p>
              )}

              {jobs?.latest && (
                <div className="review-field">
                  <h4>Thông tin lỗi xử lý</h4>
                  <p>Mã tác vụ: {jobs.latest.job_id}</p>
                  <p>Trạng thái: {resolveStatusLabel(jobs.latest.status)}</p>
                  <p>
                    Mã lỗi:{" "}
                    {jobs.latest.error?.code || "—"}
                  </p>
                  <p>
                    {jobs.latest.error?.message || ""}
                  </p>
                </div>
              )}

              {detail.fields.length === 0 && (
                <p>Chưa có dữ liệu trích xuất.</p>
              )}

              {detail.fields.filter((field) => field.field_name !== "page_text" && isApplicableDocumentField(field)).map((field) => (
                <FieldEditor
                  key={field.id}
                  field={field}
                  documentType={detail.document_type}
                  validations={detail.validations}
                  disabled={busy || !reviewable}
                  onSave={handleSave}
                />
              ))}

              {detail.fields.some((field) => field.field_name === "page_text") && (
                <details className="review-page-text">
                  <summary>Nội dung chữ đọc được từ chứng từ</summary>
                  {detail.fields.filter((field) => field.field_name === "page_text").map((field) => (
                    <pre key={field.id} className="review-xml">{field.raw_value || "—"}</pre>
                  ))}
                </details>
              )}

              <h3>Kiểm tra toàn chứng từ</h3>

              {detail.validations
                .filter(
                  (item) =>
                    item.scope === "whole_document"
                )
                .map((item) => (
                  <p key={item.id}>
                    <span title={item.rule_code}>
                      {resolveValidationLabel(item.rule_code)}
                    </span>
                    {": "}
                    {resolveValidationStatus(item.status)}
                    {" — "}
                    {item.message || describeValidationDetails(item)}
                  </p>
                ))}
            </div>
          </div>

          <div className="review-panel">
            <h3>Lịch sử chỉnh sửa</h3>

            <ChangeHistory changes={detail.changes} />
          </div>

          {(reviewable || processingError) && (
            <div className="review-panel">
              <h3>Kết quả kiểm duyệt</h3>

              <label>
                <span>Ghi chú / Lý do xử lý<span className="required-marker"> (*)</span></span>
                <textarea
                  value={note}
                  maxLength={2000}
                  disabled={busy}
                  required
                  onChange={(event) =>
                    setNote(event.target.value)
                  }
                />
              </label>

              <div className="review-field-actions">
                {reviewable && (
                  <>
                    <button
                      disabled={
                        busy ||
                        !note.trim() ||
                        !detail.can_submit_to_manager
                      }
                      onClick={() =>
                        handleSubmit(
                          REVIEW_OUTCOMES.REVIEWED
                        )
                      }
                    >
                      Xác nhận và gửi Manager
                    </button>

                    <button
                      className="secondary"
                      disabled={busy || !note.trim()}
                      onClick={() =>
                        handleSubmit(
                          REVIEW_OUTCOMES.NEEDS_RESUBMISSION
                        )
                      }
                    >
                      Trả về Requester
                    </button>
                  </>
                )}

                {processingError && (
                  <button
                    disabled={busy || !note.trim()}
                    onClick={() =>
                      handleSubmit(
                        REVIEW_OUTCOMES.PROCESSING_RETRY
                      )
                    }
                  >
                    Yêu cầu Retry
                  </button>
                )}

                <button
                  className="secondary"
                  disabled={busy || !note.trim()}
                  onClick={() =>
                    handleSubmit(
                      REVIEW_OUTCOMES.MANUAL_INVESTIGATION
                    )
                  }
                >
                  Manual Investigation
                </button>
              </div>
            </div>
          )}
        </>
      )}
    </section>
  );
}
