interface LoomLogoProps {
  size?: number;
  className?: string;
}

export function LoomLogo({ size = 24, className = "" }: LoomLogoProps) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 32 32"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
      className={className}
      aria-hidden="true"
    >
      <rect
        x="1"
        y="1"
        width="30"
        height="30"
        rx="8"
        fill="var(--bg-surface)"
        stroke="var(--border-strong)"
        strokeWidth="1.2"
      />
      <path
        d="M10 7.5V24.5M16 7.5V24.5M22 7.5V24.5"
        stroke="var(--accent)"
        strokeWidth="1.4"
        strokeLinecap="round"
        strokeOpacity="0.48"
      />
      <path
        d="M7.5 12H24.5M7.5 20H24.5"
        stroke="var(--ink-primary)"
        strokeWidth="1.75"
        strokeLinecap="round"
      />
      <circle cx="16" cy="16" r="2.75" fill="var(--accent)" />
    </svg>
  );
}
