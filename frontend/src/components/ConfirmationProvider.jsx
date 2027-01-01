import React, { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";
import "../styles/confirmation.css";

const ConfirmationContext = createContext(null);

export function ConfirmationProvider({ children }) {
  const [dialog, setDialog] = useState(null);
  const resolveRef = useRef(null);
  const cancelRef = useRef(null);
  const confirmRef = useRef(null);
  const dialogRef = useRef(null);
  const previousFocusRef = useRef(null);
  const wasOpenRef = useRef(false);

  const confirmAction = useCallback((options) => {
    if (resolveRef.current) return Promise.resolve(false);
    previousFocusRef.current = document.activeElement;
    return new Promise((resolve) => {
      resolveRef.current = resolve;
      setDialog({
        title: options.title || "Xác nhận thao tác",
        message: options.message || "Bạn có chắc chắn muốn tiếp tục?",
        confirmText: options.confirmText || "Xác nhận",
        cancelText: options.cancelText || "Hủy",
      });
    });
  }, []);

  const finish = useCallback((value) => {
    const resolve = resolveRef.current;
    resolveRef.current = null;
    setDialog(null);
    resolve?.(value);
  }, []);

  useEffect(() => {
    if (!dialog) {
      if (wasOpenRef.current) previousFocusRef.current?.focus();
      wasOpenRef.current = false;
      return undefined;
    }
    wasOpenRef.current = true;
    const element = dialogRef.current;
    if (element && !element.open) element.showModal();
    cancelRef.current?.focus();
    const closeOnEscape = (event) => {
      if (event.key === "Escape") {
        event.preventDefault();
        finish(false);
      } else if (event.key === "Tab") {
        event.preventDefault();
        (event.shiftKey ? cancelRef : confirmRef).current?.focus();
      }
    };
    document.addEventListener("keydown", closeOnEscape);
    return () => {
      document.removeEventListener("keydown", closeOnEscape);
      if (element?.open) element.close();
    };
  }, [dialog, finish]);

  return (
    <ConfirmationContext.Provider value={confirmAction}>
      {children}
      {dialog && (
        <dialog ref={dialogRef} className="confirmation-backdrop" aria-modal="true"
          aria-labelledby="confirmation-title" aria-describedby="confirmation-message"
          onCancel={(event) => { event.preventDefault(); finish(false); }}
          onMouseDown={(event) => { if (event.target === event.currentTarget) finish(false); }}>
          <section className="confirmation-dialog">
            <h2 id="confirmation-title">{dialog.title}</h2>
            <p id="confirmation-message">{dialog.message}</p>
            <div className="confirmation-actions">
              <button type="button" className="secondary" ref={cancelRef} onClick={() => finish(false)}>
                {dialog.cancelText}
              </button>
              <button type="button" ref={confirmRef} onClick={() => finish(true)}>{dialog.confirmText}</button>
            </div>
          </section>
        </dialog>
      )}
    </ConfirmationContext.Provider>
  );
}

export function useConfirm() {
  const confirmAction = useContext(ConfirmationContext);
  if (!confirmAction) throw new Error("ConfirmationProvider chưa được khởi tạo.");
  return confirmAction;
}
