import { useState } from "react";

export interface BrandMarkProps {
  size?: "sm" | "md" | "lg" | number;
  className?: string;
  decorative?: boolean;
}

const SIZE_MAP: Record<"sm" | "md" | "lg", number> = {
  sm: 28,
  md: 38,
  lg: 56,
};

const SOURCES = [`${import.meta.env.BASE_URL}logo.svg`, `${import.meta.env.BASE_URL}logo.png`];

export function BrandMark({ size = "md", className, decorative = false }: BrandMarkProps) {
  const [sourceIndex, setSourceIndex] = useState(0);
  const [failed, setFailed] = useState(false);
  const px = typeof size === "number" ? size : SIZE_MAP[size];
  const sizeClass = typeof size === "string" ? `brand-mark-${size}` : "";
  const wrapperClass = ["brand-mark", sizeClass, className].filter(Boolean).join(" ");

  return (
    <span
      className={wrapperClass}
      style={{ width: px, height: px }}
      aria-hidden={decorative ? true : undefined}
    >
      {!failed ? (
        <img
          src={SOURCES[sourceIndex]}
          alt={decorative ? "" : "EasyContur"}
          width={px}
          height={px}
          className="brand-mark-img"
          onError={() => {
            if (sourceIndex < SOURCES.length - 1) {
              setSourceIndex(sourceIndex + 1);
            } else {
              setFailed(true);
            }
          }}
        />
      ) : (
        <svg
          className="brand-mark-svg"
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
      )}
    </span>
  );
}
