"use client";

import { Icon, type IconName } from "@/components/icon";

type IconActionButtonProps = {
  icon: IconName;
  label: string;
  tooltip?: string;
  title?: string;
  spinning?: boolean;
  disabled?: boolean;
  busy?: boolean;
  onClick: () => void;
  className?: string;
  variant?: "toolbar" | "compact";
  tone?: "primary" | "muted";
  testId?: string;
};

/** Accessible icon-only action button with hover and keyboard-focus tooltip. */
export function IconActionButton({
  icon,
  label,
  tooltip,
  title,
  spinning = false,
  disabled = false,
  busy = false,
  onClick,
  className = "",
  variant = "toolbar",
  tone = "muted",
  testId,
}: IconActionButtonProps) {
  const description = tooltip ?? label;
  const classes = [
    "icon-action-btn",
    variant === "compact" ? "icon-action-compact" : "icon-action-toolbar",
    tone === "primary" ? "icon-action-primary" : "",
    className,
  ]
    .filter(Boolean)
    .join(" ");

  return (
    <button
      type="button"
      className={classes}
      aria-label={label}
      title={title ?? description}
      data-tooltip={description}
      data-testid={testId}
      disabled={disabled || busy}
      aria-busy={busy}
      onClick={onClick}
    >
      <Icon name={icon} className={spinning ? "spinning" : ""} />
    </button>
  );
}
