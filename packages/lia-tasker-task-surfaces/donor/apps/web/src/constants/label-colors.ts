// @ts-nocheck
/**
 * Explicit mid-chroma oklch swatches for day + night.
 * Do not use `var(--color-*-500)` here: Tailwind may not emit those CSS
 * variables when colors are only applied via inline styles.
 * Values stay independent of Appearance Style brand so labels stay scannable.
 */
const labelColors = [
  { value: "gray", label: "Stone", color: "oklch(0.58 0.02 260)" },
  { value: "dark-gray", label: "Slate", color: "oklch(0.48 0.03 260)" },
  { value: "purple", label: "Lavender", color: "oklch(0.55 0.17 300)" },
  { value: "teal", label: "Sage", color: "oklch(0.55 0.12 170)" },
  { value: "green", label: "Forest", color: "oklch(0.55 0.15 150)" },
  { value: "yellow", label: "Amber", color: "oklch(0.72 0.14 85)" },
  { value: "orange", label: "Terracotta", color: "oklch(0.65 0.16 50)" },
  { value: "pink", label: "Rose", color: "oklch(0.60 0.16 10)" },
  { value: "red", label: "Crimson", color: "oklch(0.58 0.20 25)" },
];

export default labelColors;
