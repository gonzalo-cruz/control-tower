"use client";

import type { ButtonHTMLAttributes, ReactNode } from "react";
import type { DataRegionState } from "@/types/control-tower";

export interface CtButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: "default" | "primary" | "ghost" | "danger";
  loading?: boolean;
}

export function CtButton({
  variant = "default",
  loading = false,
  disabled,
  className = "",
  children,
  ...rest
}: CtButtonProps) {
  const variantClass =
    variant === "primary"
      ? "ct-btn--primary"
      : variant === "ghost"
        ? "ct-btn--ghost"
        : variant === "danger"
          ? "ct-btn--danger"
          : "";

  return (
    <button
      type="button"
      disabled={disabled || loading}
      aria-busy={loading || undefined}
      className={`ct-btn ${variantClass} ${className}`.trim()}
      {...rest}
    >
      {loading ? (
        <span className="ct-measure text-xs" aria-hidden="true">
          …
        </span>
      ) : null}
      <span>{children}</span>
    </button>
  );
}

export interface CtStateFrameProps {
  state: DataRegionState;
  emptyTitle: string;
  emptyActionLabel?: string;
  emptyDescription: string;
  onEmptyAction?: () => void;
  errorMessage?: string | null;
  onRetry?: () => void;
  loadingRows?: number;
  children: ReactNode;
}

/**
 * Enforces Hallmark App-Screen 4-state contract (loading, empty, error, ready)
 * on every data-backed region across Operations Theatre and Forensics Workbench.
 */
export function CtStateFrame({
  state,
  emptyTitle,
  emptyDescription,
  emptyActionLabel,
  onEmptyAction,
  errorMessage,
  onRetry,
  loadingRows = 3,
  children,
}: CtStateFrameProps) {
  if (state === "loading") {
    return (
      <div
        className="flex flex-col gap-xs p-md"
        role="status"
        aria-live="polite"
        aria-label="Loading telemetry region"
      >
        {Array.from({ length: loadingRows }).map((_, index) => (
          <div
            key={index}
            className="ct-skeleton h-8 w-full"
            style={{ opacity: 1 - index * 0.14 }}
          />
        ))}
      </div>
    );
  }

  if (state === "error") {
    return (
      <div
        role="alert"
        className="flex flex-col gap-sm border-l-2 border-error bg-error-soft p-md"
      >
        <div className="flex items-center justify-between gap-sm">
          <span className="text-sm font-medium text-ink">
            Telemetry link interrupted
          </span>
          {onRetry ? (
            <CtButton onClick={onRetry} variant="default">
              Retry request
            </CtButton>
          ) : null}
        </div>
        <p className="text-sm text-ink-2">
          {errorMessage ??
            "Backend endpoint did not respond. Verify FastAPI is running on NEXT_PUBLIC_API_URL."}
        </p>
      </div>
    );
  }

  if (state === "empty") {
    return (
      <div className="flex flex-col items-start gap-sm p-md">
        <p className="text-sm font-medium text-ink">{emptyTitle}</p>
        <p className="text-sm text-muted max-w-[54ch]">{emptyDescription}</p>
        {emptyActionLabel && onEmptyAction ? (
          <CtButton variant="default" onClick={onEmptyAction}>
            {emptyActionLabel}
          </CtButton>
        ) : null}
      </div>
    );
  }

  return <>{children}</>;
}
