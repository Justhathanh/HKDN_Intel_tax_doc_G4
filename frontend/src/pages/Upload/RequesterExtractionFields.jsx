import React from "react";
import { fieldReview } from "./requesterOcrReview.js";

const fieldLabels = {
  present: "Có dữ liệu", missing: "Thiếu dữ liệu", low_confidence: "Độ tin cậy thấp",
  invalid: "Không hợp lệ", failed: "Thất bại", needs_review: "Cần kiểm tra",
  corrected: "Đã hiệu chỉnh",
};
const ruleLabels = { failed: "Lỗi", warning: "Cảnh báo", not_checked: "Chưa kiểm tra", skipped: "Bỏ qua" };
const valueText = (value) => value == null || value === "" ? "—" : String(value);

function FieldCard({ field, validations, notes, editable, onNote, onToggle }) {
  const { issues, missing, lowConfidence, failed, confidence } = fieldReview(field, validations);
  const marked = Object.hasOwn(notes, field.field_name);
  return (
    <article className={"g100-field" + (failed || missing ? " g100-field-error" :
      lowConfidence || issues.some((item) => item.status === "warning") ? " g100-field-warn" : "")}>
      <div className="g100-field-title">
        <code>{field.field_name}</code>
        <span>Confidence: <strong>{confidence}</strong></span>
      </div>
      <div className="g100-field-status">
        <span>{fieldLabels[field.field_status] || field.field_status || "Chưa có trạng thái"}</span>
        {missing && field.field_status !== "missing" && <strong className="g100-flag-error">Thiếu dữ liệu</strong>}
        {lowConfidence && field.field_status !== "low_confidence" && <strong className="g100-flag-warn">Độ tin cậy thấp</strong>}
      </div>
      <dl className="g100-values">
        <dt>Giá trị OCR gốc</dt><dd>{valueText(field.raw_value)}</dd>
        <dt>Chuẩn hóa</dt><dd>{valueText(field.normalized_value)}</dd>
        <dt>Giá trị hiệu lực</dt><dd>{valueText(field.effective_value)}</dd>
        {field.corrected_value != null && <><dt>Đã hiệu chỉnh</dt><dd>{valueText(field.corrected_value)}</dd></>}
      </dl>
      {issues.length > 0 && (
        <ul className="g100-field-rules">
          {issues.map((item) => (
            <li key={item.id} className={item.status === "failed" ? "g100-flag-error" : "g100-flag-warn"}>
              <strong>{ruleLabels[item.status]} · {item.rule_code}</strong>
              {item.message && <div>{item.message}</div>}
              {item.details?.expected_value != null && <div>Giá trị kỳ vọng: {String(item.details.expected_value)}</div>}
              {item.details?.actual_value != null && <div>Giá trị thực tế: {String(item.details.actual_value)}</div>}
            </li>
          ))}
        </ul>
      )}
      {editable && (
        <div className="g100-note">
          <label><input type="checkbox" checked={marked}
            onChange={(event) => onToggle(field.field_name, event.target.checked)} /> Ghi chú trường sai</label>
          {marked && (
            <label>Ghi chú cho <code>{field.field_name}</code>
              <textarea rows={2} maxLength={500} value={notes[field.field_name]}
                placeholder="Mô tả dữ liệu cần Reviewer kiểm tra"
                onChange={(event) => onNote(field.field_name, event.target.value)} />
              <small>{notes[field.field_name].length}/500 ký tự · Chưa lưu</small>
            </label>
          )}
        </div>
      )}
    </article>
  );
}

export default function RequesterExtractionFields({ detail, editable, notes, onNote, onToggle }) {
  if (!detail) return null;
  const fields = detail.fields || [];
  const structured = fields.filter((field) => field.field_name !== "page_text");
  const rawPages = fields.filter((field) => field.field_name === "page_text");
  return (
    <section className="g100-extraction" aria-label="Kết quả trích xuất theo trường">
      <h4>Dữ liệu trích xuất ({structured.length} trường)</h4>
      {editable && <p className="g100-help">Đánh dấu trường sai và ghi chú ngay tại trường. Ghi chú chỉ được lưu khi bấm chuyển Reviewer với quyết định Sai dữ liệu. Các trường cùng field_name dùng chung một ghi chú.</p>}
      {!structured.length && <p>Chưa có dữ liệu trích xuất có cấu trúc từ Backend.</p>}
      {structured.map((field) => <FieldCard key={field.id} field={field}
        validations={detail.validations || []} notes={notes} editable={editable}
        onNote={onNote} onToggle={onToggle} />)}
      {rawPages.map((field) => (
        <details key={field.id} className="g100-raw">
          <summary>Văn bản OCR gốc (page_text) · {fieldReview(field).confidence}</summary>
          <pre>{valueText(field.raw_value)}</pre>
        </details>
      ))}
    </section>
  );
}
