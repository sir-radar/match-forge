"use client";

import Link from "next/link";
import { useState } from "react";
import { OperationFeedbackNotice } from "@/components/operation-feedback";
import {
  dismissOperationalNotification,
  type OperationalNotification,
  useIsOperationalNotificationDismissed,
  useOperationalNotifications,
} from "@/lib/operational-notifications";

const PREVIEW_LIMIT = 4;

export function OperationalNotifications() {
  const notifications = useOperationalNotifications();
  const [inspecting, setInspecting] = useState<OperationalNotification | null>(null);

  if (notifications.length === 0 && !inspecting) return null;

  return (
    <>
      {notifications.length > 0 && (
        <section className="operational-notifications" aria-label="Operational notifications">
          {notifications.map((notification) => (
            <NotificationCard
              key={notification.incidentKey}
              notification={notification}
              onViewAll={() => setInspecting(notification)}
            />
          ))}
        </section>
      )}
      {inspecting && (
        <NotificationDetailsModal
          notification={inspecting}
          onClose={() => setInspecting(null)}
        />
      )}
    </>
  );
}

function NotificationCard({
  notification,
  onViewAll,
}: {
  notification: OperationalNotification;
  onViewAll: () => void;
}) {
  const dismissed = useIsOperationalNotificationDismissed(notification.incidentKey);
  if (dismissed) return null;

  const total = notification.affectedFixtures.length;
  const showAllInline = total <= PREVIEW_LIMIT;
  const preview = showAllInline
    ? notification.affectedFixtures
    : notification.affectedFixtures.slice(0, PREVIEW_LIMIT);

  return (
    <OperationFeedbackNotice
      operationKey={notification.incidentKey}
      tone={notification.tone}
      testId={`operational-notification-${notification.feature.toLowerCase().replace(/\s+/g, "-")}`}
      className="operational-notification-card"
    >
      <div className="space-y-1.5">
        <p className="font-semibold">{notification.title}</p>
        <p>{notification.summary}</p>
        {preview.length > 0 && (
          <ul className="list-disc pl-5 text-sm space-y-0.5">
            {preview.map((item) => (
              <li key={`${item.fixtureId}:${item.issueType}`}>
                <span>{item.fixtureName}</span>
                {item.competitionName ? <span className="mf-muted"> ({item.competitionName})</span> : null}
                <span> — {item.issueLabel}</span>
                {showAllInline && (
                  <>
                    {" · "}
                    <Link prefetch={false} href={item.actionHref} className="underline">
                      {item.actionLabel}
                    </Link>
                  </>
                )}
              </li>
            ))}
          </ul>
        )}
        <div className="flex flex-wrap items-center gap-3 pt-1 text-sm">
          {!showAllInline && (
            <button type="button" className="underline font-medium" onClick={onViewAll}>
              View all {total} affected fixtures
            </button>
          )}
          <Link prefetch={false} href={notification.inspectHref} className="underline">
            {notification.inspectLabel}
          </Link>
        </div>
      </div>
    </OperationFeedbackNotice>
  );
}

function NotificationDetailsModal({
  notification,
  onClose,
}: {
  notification: OperationalNotification;
  onClose: () => void;
}) {
  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label={`${notification.title} — All affected fixtures`}
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4"
    >
      <div className="max-h-[85vh] w-full max-w-2xl overflow-y-auto rounded border border-mf-outline bg-mf-surface p-5 shadow-lg">
        <div className="flex items-start justify-between gap-4 border-b border-mf-outline pb-3">
          <div>
            <p className="text-xs uppercase tracking-wide mf-muted">{notification.feature}</p>
            <h2 className="text-lg font-semibold">{notification.title}</h2>
            <p className="text-sm mt-1">{notification.summary}</p>
          </div>
          <button
            type="button"
            aria-label="Close affected fixtures details"
            className="rounded px-2 py-1 text-sm underline"
            onClick={onClose}
          >
            Close
          </button>
        </div>
        <ul className="divide-y divide-mf-outline py-2 text-sm">
          {notification.affectedFixtures.map((item) => (
            <li key={`${item.fixtureId}:${item.issueType}`} className="py-2.5 flex flex-wrap items-start justify-between gap-2">
              <div>
                <p className="font-medium">
                  {item.fixtureName}
                  {item.competitionName ? <span className="font-normal mf-muted"> · {item.competitionName}</span> : null}
                </p>
                <p className="mf-muted">
                  Issue: {item.issueLabel}
                  {item.failureReason ? ` — ${item.failureReason}` : ""}
                </p>
              </div>
              <Link prefetch={false} href={item.actionHref} className="underline shrink-0" onClick={onClose}>
                {item.actionLabel}
              </Link>
            </li>
          ))}
        </ul>
        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-mf-outline pt-3 text-sm">
          <Link prefetch={false} href={notification.inspectHref} className="underline" onClick={onClose}>
            {notification.inspectLabel}
          </Link>
          <div className="flex items-center gap-3">
            <button
              type="button"
              className="underline"
              onClick={() => {
                dismissOperationalNotification(notification.incidentKey);
                onClose();
              }}
            >
              Dismiss notification
            </button>
            <button type="button" className="rounded border border-mf-outline px-3 py-1" onClick={onClose}>
              Done
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
