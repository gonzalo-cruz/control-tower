import type { Config } from "tailwindcss";

const config: Config = {
  content: ["./src/**/*.{js,ts,jsx,tsx,mdx}"],
  theme: {
    extend: {
      colors: {
        paper: "var(--color-paper)",
        "paper-2": "var(--color-paper-2)",
        "paper-3": "var(--color-paper-3)",
        ink: "var(--color-ink)",
        "ink-2": "var(--color-ink-2)",
        muted: "var(--color-muted)",
        "muted-2": "var(--color-muted-2)",
        rule: "var(--color-rule)",
        "rule-2": "var(--color-rule-2)",
        accent: "var(--color-accent)",
        "accent-ink": "var(--color-accent-ink)",
        "accent-soft": "var(--color-accent-soft)",
        "accent-2": "var(--color-accent-2)",
        "accent-2-soft": "var(--color-accent-2-soft)",
        warn: "var(--color-warn)",
        "warn-soft": "var(--color-warn-soft)",
        error: "var(--color-error)",
        "error-soft": "var(--color-error-soft)",
        success: "var(--color-success)",
        "success-soft": "var(--color-success-soft)",
        focus: "var(--color-focus)",
      },
      fontFamily: {
        sans: ["var(--font-body)"],
        display: ["var(--font-display)"],
        mono: ["var(--font-outlier)"],
      },
      spacing: {
        "3xs": "var(--space-3xs)",
        "2xs": "var(--space-2xs)",
        xs: "var(--space-xs)",
        sm: "var(--space-sm)",
        md: "var(--space-md)",
        lg: "var(--space-lg)",
        xl: "var(--space-xl)",
        rail: "var(--height-rail)",
      },
      borderRadius: {
        none: "0px",
        card: "var(--radius-card)",
        control: "var(--radius-pill)",
      },
      fontSize: {
        xs: ["var(--text-xs)", { lineHeight: "1.35" }],
        sm: ["var(--text-sm)", { lineHeight: "1.4" }],
        md: ["var(--text-md)", { lineHeight: "1.5" }],
        title: ["var(--text-title)", { lineHeight: "1.3", letterSpacing: "-0.01em" }],
        section: ["var(--text-xl)", { lineHeight: "1.15", letterSpacing: "-0.025em" }],
        display: ["var(--text-display)", { lineHeight: "1.08", letterSpacing: "-0.03em" }],
        lg: ["var(--text-lg)", { lineHeight: "1.25" }],
        xl: ["var(--text-xl)", { lineHeight: "1.1" }],
        "hud-hero": [
          "var(--text-hud-hero)",
          { lineHeight: "0.96", letterSpacing: "-0.03em" },
        ],
        "hud-sub": [
          "var(--text-hud-sub)",
          { lineHeight: "1.05", letterSpacing: "-0.02em" },
        ],
      },
      transitionDuration: {
        micro: "var(--dur-micro)",
        short: "var(--dur-short)",
      },
      transitionTimingFunction: {
        "ct-out": "var(--ease-out)",
        "ct-in": "var(--ease-in)",
      },
    },
  },
  plugins: [],
};

export default config;
