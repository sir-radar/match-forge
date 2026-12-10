"use client";

import type { ReactNode } from "react";
import { Icon } from "@/components/icon";
import { dismissAllFeedback, dismissFeedback, useOperationDismissed, useVisibleFeedbackKeys } from "@/lib/operation-feedback";

export const CLEAN_SUCCESS_EXPIRE_MS = 12_000;

export type FeedbackTone = "info" | "success" | "warning" | "error";

export function OperationFeedbackNotice({
  operationKey,
  tone = "info",
  autoExpireMs,
  testId,
  className = "",
  children,
}: {
  operationKey: string | null | undefined;
  tone?: FeedbackTone;
  autoExpireMs?: number;
  testId?: string;
  className?: string;
  children: ReactNode;
}) {
  const dismissed = useOperationDismissed(operationKey, autoExpireMs);
  if (!operationKey || dismissed) return null;
  return (
    <div
      className={`operation-feedback operation-feedback-${tone} ${className}`.trim()}
      data-testid={testId}
      role={tone === "error" ? "alert" : "status"}
      aria-live={tone === "error" ? "assertive" : "polite"}
    >
      <div className="operation-feedback-body">{children}</div>
      <button
        type="button"
        className="operation-feedback-dismiss"
        aria-label="Dismiss notification"
        title="Dismiss notification"
        onClick={() => dismissFeedback(operationKey)}
      >
        <Icon name="x" />
      </button>
    </div>
  );
}

export function DismissAllNotificationsButton({ keys }: { keys: readonly string[] }) {
  const visible = useVisibleFeedbackKeys(keys);
  if (visible.length < 2) return null;
  return (
    <div className="operation-feedback-toolbar">
      <button
        type="button"
        className="operation-feedback-dismiss-all"
        onClick={() => dismissAllFeedback(visible)}
      >
        Dismiss all ({visible.length})
      </button>
    </div>
  );
}
