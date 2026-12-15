import { type ReactNode, useEffect, useId, useRef } from "react";

interface ConfirmModalProps {
  open: boolean;
  title: string;
  onClose: () => void;
  children: ReactNode;
  footer?: ReactNode;
  wide?: boolean;
  eyebrow?: string;
  closeDisabled?: boolean;
}

export function ConfirmModal({
  open,
  title,
  onClose,
  children,
  footer,
  wide = false,
  eyebrow,
  closeDisabled = false,
}: ConfirmModalProps) {
  const titleId = useId();
  const dialogRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const previous = document.activeElement as HTMLElement | null;
    dialogRef.current?.focus();
    function onKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape" && !closeDisabled) {
        onClose();
      }
    }
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      previous?.focus?.();
    };
  }, [open, onClose, closeDisabled]);

  if (!open) return null;

  return (
    <div className="modal-layer">
      <button
        type="button"
        className="modal-backdrop"
        aria-label="Закрыть окно"
        onClick={() => {
          if (!closeDisabled) onClose();
        }}
      />
      <div
        className={wide ? "modal-card modal-card-wide" : "modal-card"}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        ref={dialogRef}
        tabIndex={-1}
      >
        <div className="modal-head">
          <div>
            {eyebrow && <span className="eyebrow">{eyebrow}</span>}
            <h2 id={titleId} className={eyebrow ? "mt-12" : undefined}>
              {title}
            </h2>
          </div>
          <button
            type="button"
            className="btn btn-quiet btn-small"
            onClick={onClose}
            disabled={closeDisabled}
            aria-label="Закрыть окно"
          >
            Закрыть
          </button>
        </div>
        <div className="modal-body">{children}</div>
        {footer && <div className="modal-actions">{footer}</div>}
      </div>
    </div>
  );
}
