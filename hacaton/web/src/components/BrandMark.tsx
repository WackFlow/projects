import { useState } from "react";

export interface BrandMarkProps {
  size?: "sm" | "md" | "lg" | number;
  className?: string;
  decorative?: boolean;
}

const SIZE_MAP: Record<"sm" | "md" | "lg", number> = {
  sm: 26,
  md: 36,
  lg: 56,
};

export function BrandMark({ size = "md", className, decorative = false }: BrandMarkProps) {
  const [failed, setFailed] = useState(false);
  const px = typeof size === "number" ? size : SIZE_MAP[size];

  if (!failed) {
    return (
      <img
        src="/logo.svg"
        alt={decorative ? "" : "EasyContur"}
        width={px}
        height={px}
        className={className ? `brand-mark-img ${className}` : "brand-mark-img"}
        style={{ width: px, height: px }}
        onError={() => setFailed(true)}
      />
    );
  }

  return (
    <svg
      className={className ? `brand-mark-svg ${className}` : "brand-mark-svg"}
      width={px}
      height={px}
      viewBox="0 0 64 64"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
      role={decorative ? undefined : "img"}
      aria-hidden={decorative ? true : undefined}
      aria-label={decorative ? undefined : "EasyContur"}
    >
      {!decorative && <title>EasyContur</title>}
      <rect x="2" y="2" width="60" height="60" rx="19" fill="var(--color-sand-soft)" />
      <path
        d="M22 19.5h22M22 19.5v25c0 2.2 1.8 4 4 4h18M22 32h15"
        stroke="var(--color-clay)"
        strokeWidth="3.2"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <path
        d="M31 25.5c7.2 0 13 5.6 13 12.2 0 4.4-2.4 8.2-6 10.3"
        stroke="var(--color-sage)"
        strokeWidth="2.2"
        strokeLinecap="round"
        opacity="0.75"
      />
      <circle cx="45.5" cy="19" r="3.2" fill="var(--color-clay)" />
    </svg>
  );
}
