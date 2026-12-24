import React from "react";
import { classificationView } from "./classification.js";
import "../../styles/classification.css";

export default function ClassificationPanel({ classification, unavailable = false }) {
  const result = classificationView(classification);

  return (
    <section className="g56-classification" aria-label="Kết quả phân loại chứng từ">
      <h3>Kết quả phân loại chứng từ</h3>

      {result.kind === "missing" ? (
        <p className="g56-classification-message" role="status">
          {unavailable
            ? "Không tải được đầy đủ dữ liệu phân loại. Hãy mở lại chi tiết để thử lại."
            : "Chưa có kết quả phân loại từ Backend."}
        </p>
      ) : result.kind === "type_only" ? (
        <>
          <div className="g56-classification-grid">
            <div>
              <span>Loại chứng từ</span>
              <strong>{result.type}</strong>
              <small>{result.typeCode}</small>
            </div>
          </div>
          <p className="g56-classification-note">
            Backend chỉ cung cấp loại chứng từ; chưa cung cấp điểm tin cậy, lý do hoặc trạng thái phân loại.
          </p>
        </>
      ) : result.kind === "invalid" ? (
        <p className="g56-classification-message g56-warning" role="status">
          Dữ liệu phân loại từ Backend không đúng cấu trúc hỗ trợ.
        </p>
      ) : (
        <>
          <div className="g56-classification-grid">
            <div>
              <span>Loại chứng từ</span>
              <strong>{result.type}</strong>
              <small>{result.typeCode}</small>
            </div>
            <div>
              <span>Trạng thái phân loại</span>
              <strong className={`g56-badge ${result.statusCode === "needs_review" ? "g56-warning" : "g56-success"}`}>
                {result.status}
              </strong>
            </div>
            <div>
              <span>Độ tin cậy</span>
              <strong>{result.confidenceText}</strong>
              <progress value={result.confidence} max={1}
                aria-label="Độ tin cậy phân loại" />
            </div>
            <div>
              <span>Cho phép trích xuất nghiệp vụ</span>
              <strong>{result.allowExtraction ? "Có" : "Không"}</strong>
            </div>
            <div>
              <span>Trạng thái đích do bộ phân loại đề xuất</span>
              <strong>{result.targetState}</strong>
            </div>
          </div>
          <div className="g56-classification-reason">
            <span>Lý do phân loại</span>
            <p>{result.reason || "Không có mô tả"}</p>
          </div>
          {result.statusCode === "needs_review" && (
            <p className="g56-classification-message g56-warning" role="status">
              Kết quả phân loại cần được kiểm tra.
            </p>
          )}
          <p className="g56-classification-note">
            Phân loại không phải là phê duyệt chứng từ.
          </p>
        </>
      )}
    </section>
  );
}
