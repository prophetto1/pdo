// One-shot: retheme PDO day/night presets to Linear's visual language.
// Replaces the two preset section contents in src/config/visual.manifest.json,
// restores Inter as the UI font, and sets Linear radii in the shared scales
// section. The repo's own `manifest:emit` regenerates tokens.css +
// builtin-themes.json afterwards. Delete after use.
import { readFileSync, writeFileSync } from 'node:fs'

const manifestPath = new URL('../src/config/visual.manifest.json', import.meta.url)
const manifest = JSON.parse(readFileSync(manifestPath, 'utf8'))

const night = `/* ════════════════════════════════════════════════════════════════════════
 * 3. THEME: NIGHT (.dark) — Linear dark.
 *    Canvas #08090a, raised #101112, overlay #16171a, indigo #5e6ad2 accent,
 *    hairline white-alpha borders, calm low-contrast chrome (#8a8f98).
 * ════════════════════════════════════════════════════════════════════════ */
.dark {
  color-scheme: dark;

  /* — Surface roles (dark: higher number = lighter / more raised) — */
  --surface-base: #08090a;   /* canvas behind panels / gaps */
  --surface-sunken: #0a0b0d; /* wells, inset tracks */
  --surface-raised: #101112; /* = --card */
  --surface-overlay: #16171a;/* = --popover, floats higher */
  --surface-hover: #1c1d21;  /* = --accent */
  --surface-highlight: inset 0 1px 0 rgba(255, 255, 255, 0.05);

  /* — Canonical semantic palette (shadcn) — */
  --background: #08090a;
  --foreground: #f7f8f8;
  --card: var(--surface-raised);
  --card-foreground: var(--foreground);
  --popover: var(--surface-overlay);
  --popover-foreground: var(--foreground);
  --secondary: #1c1d21;
  --secondary-foreground: var(--foreground);
  --muted: #141516;
  --muted-foreground: var(--ink-3);
  --accent: #1f2023;
  --accent-foreground: var(--foreground);
  --border: rgba(255, 255, 255, 0.08);
  --border-strong: rgba(255, 255, 255, 0.16);
  --divider: rgba(255, 255, 255, 0.06);
  --input: rgba(255, 255, 255, 0.12);
  --primary: #5e6ad2;
  --primary-foreground: #ffffff;
  --ring: color-mix(in oklab, var(--primary) 60%, transparent);

  /* — Ink ramp — */
  --ink-1: var(--foreground);
  --ink-2: #8a8f98;  /* Linear secondary text */
  --ink-3: #7d828b;  /* muted label — clears 4.5:1 on the canvas */
  --ink-4: #62666d;  /* meta */
  --text-2: var(--ink-2);
  --text-4: var(--ink-4);
  --border-hairline: rgba(255, 255, 255, 0.06);
  --success: #4cb782;
  --warning: #f2994a;

  /* — Elevation — */
  --elevation-1: 0 1px 2px rgba(0, 0, 0, 0.45), 0 4px 12px -4px rgba(0, 0, 0, 0.5);
  --elevation-2: 0 2px 6px rgba(0, 0, 0, 0.5), 0 16px 40px -12px rgba(0, 0, 0, 0.6);
  --elevation-3: 0 4px 10px rgba(0, 0, 0, 0.55), 0 28px 60px -16px rgba(0, 0, 0, 0.7);

  /* — Sidebar — */
  --sidebar: #0d0e10;
  --sidebar-foreground: var(--foreground);
  --sidebar-primary: #5e6ad2;
  --sidebar-primary-foreground: #ffffff;
  --sidebar-accent: #17181b;
  --sidebar-accent-foreground: var(--foreground);
  --sidebar-hover: #17181b;
  --sidebar-active: #1f2024;
  --sidebar-border: rgba(255, 255, 255, 0.06);
  --sidebar-ring: var(--ring);

  /* — Rail chrome — */
  --rail-panel: var(--sidebar);
  --rail-hover: var(--sidebar-hover);
  --rail-fg: var(--ink-1);
  --rail-fg-secondary: var(--ink-2);
  --rail-fg-muted: var(--ink-3);
  --rail-fg-subtle: var(--ink-4);
  --rail-active-fg: var(--rail-fg);
  --rail-active-bg: var(--sidebar-active);
  --rail-divider: var(--divider);
  --rail-overlay: var(--popover);
  --rail-menu-border: var(--border);
  --rail-menu-shadow: var(--elevation-3);
  --rail-brand-from: #8a92e8;
  --rail-brand-to: #5e6ad2;
  --rail-brand-fg: #ffffff;
  --rail-brand-highlight: inset 0 1px 0 rgba(255, 255, 255, 0.2);
  --rail-radius: var(--radius-control);
  --rail-presence-idle: var(--warning);
  --rail-presence-offline: var(--ink-4);
  --rail-danger: var(--destructive);

  /* — Workbench dock-tab icon — */
  --wb-tab-icon: #f7f8f8;
  --wb-tab-icon-active: var(--primary);

  /* — Docs content palette (--bd-*) — */
  --bd-brand: #5e6ad2;
  --brand: var(--bd-brand);
  --brand-2: #8a92e8;
  --brand-bg: rgba(94, 106, 210, 0.16);
  --brand-text: #9aa2ee;
  --bd-heading: #f7f8f8;
  --bd-on-brand: #ffffff;
  --bd-text: #f7f8f8;
  --bd-text-muted: #8a8f98;
  --bd-border: rgba(255, 255, 255, 0.08);
  --bd-card: #101112;
  --bd-background: #08090a;
  --bd-muted: #141516;
  --bd-fd-background: var(--bd-background);
  --bd-fd-muted: var(--bd-card);
  --bd-fd-popover: var(--bd-card);
  --bd-fd-card: var(--bd-card);
  --bd-fd-secondary: var(--bd-muted);
  --bd-fd-accent: rgba(255, 255, 255, 0.05);
  --bd-fd-ring: rgba(94, 106, 210, 0.4);
  --bd-fd-sidebar-muted: #0d0e10;
  --bd-fd-sidebar-secondary: var(--bd-card);
  --bd-code-text: var(--bd-text);
  --bd-code-border: rgba(255, 255, 255, 0.1);
  --bd-inline-code-bg: #1a1b1f;
  --bd-pre-bg: #0d0e10;
  --shiki-light-bg: var(--bd-pre-bg);
  --shiki-dark-bg: var(--bd-pre-bg);
}

`

const day = `/* ════════════════════════════════════════════════════════════════════════
 * 2. THEME: DAY (:root) — Linear light.
 *    White content on #f7f8f8 canvas, #e5e6e9 hairlines, indigo #5e6ad2.
 * ════════════════════════════════════════════════════════════════════════ */
:root {
  color-scheme: light;

  /* — Surface roles (light: lower number = lighter chrome, cards = pure white) — */
  --surface-base: #f7f8f8;   /* canvas behind panels / gaps */
  --surface-sunken: #ececee; /* wells, inset tracks */
  --surface-raised: #ffffff; /* = --card */
  --surface-overlay: #ffffff;/* = --popover */
  --surface-hover: #e9eaec;  /* = --accent */
  --surface-highlight: inset 0 1px 0 rgba(255, 255, 255, 0.85);

  /* — Canonical semantic palette (shadcn) — */
  --background: #ffffff;
  --foreground: #121213;
  --card: var(--surface-raised);
  --card-foreground: var(--foreground);
  --popover: var(--surface-overlay);
  --popover-foreground: var(--foreground);
  --secondary: #f4f5f6;
  --secondary-foreground: var(--foreground);
  --muted: #f4f5f6;
  --muted-foreground: var(--ink-3);
  --accent: #eceef1;
  --accent-foreground: var(--foreground);
  --border: #e5e6e9;
  --border-strong: #d0d2d7;
  --divider: #ececee;
  --input: #d6d8dd;
  --primary: #5e6ad2;
  --primary-foreground: #ffffff;
  --ring: color-mix(in oklab, var(--primary) 60%, transparent);

  /* — Ink ramp — */
  --ink-1: var(--foreground);
  --ink-2: #3f4249;  /* body secondary */
  --ink-3: #6b6f76;  /* muted label — clears 4.5:1 on white */
  --ink-4: #8a8f98;  /* meta */
  --text-2: var(--ink-2);
  --text-4: var(--ink-4);
  --border-hairline: rgba(0, 0, 0, 0.08);
  --success: #26805f;
  --warning: #b2641c;

  /* — Elevation — */
  --elevation-1: 0 1px 2px rgba(18, 19, 23, 0.05), 0 4px 12px -4px rgba(18, 19, 23, 0.08);
  --elevation-2: 0 2px 4px rgba(18, 19, 23, 0.06), 0 12px 28px -8px rgba(18, 19, 23, 0.12);
  --elevation-3: 0 4px 8px rgba(18, 19, 23, 0.07), 0 24px 50px -12px rgba(18, 19, 23, 0.18);

  /* — Sidebar — */
  --sidebar: #fbfbfc;
  --sidebar-foreground: var(--foreground);
  --sidebar-primary: #5e6ad2;
  --sidebar-primary-foreground: #ffffff;
  --sidebar-accent: #eceef1;
  --sidebar-accent-foreground: #121213;
  --sidebar-hover: #eceef1;
  --sidebar-active: #e3e5ea;
  --sidebar-border: #e5e6e9;
  --sidebar-ring: var(--ring);

  /* — Rail chrome — */
  --rail-panel: var(--sidebar);
  --rail-hover: var(--sidebar-hover);
  --rail-fg: var(--ink-1);
  --rail-fg-secondary: var(--ink-2);
  --rail-fg-muted: var(--ink-3);
  --rail-fg-subtle: var(--ink-4);
  --rail-active-fg: var(--rail-fg);
  --rail-active-bg: var(--sidebar-active);
  --rail-divider: var(--divider);
  --rail-overlay: var(--popover);
  --rail-menu-border: var(--border);
  --rail-menu-shadow: var(--elevation-3);
  --rail-brand-from: #8a92e8;
  --rail-brand-to: #5e6ad2;
  --rail-brand-fg: #ffffff;
  --rail-brand-highlight: var(--surface-highlight);
  --rail-radius: var(--radius-control);
  --rail-presence-idle: var(--warning);
  --rail-presence-offline: var(--ink-4);
  --rail-danger: var(--destructive);

  /* — Workbench dock-tab icon — */
  --wb-tab-icon: #3f4249;
  --wb-tab-icon-active: var(--primary);

  /* — Docs content palette (--bd-*) — */
  --brand: var(--bd-brand);
  --brand-2: #4f5ac9;
  --brand-bg: rgba(94, 106, 210, 0.1);
  --brand-text: #4f5ac9;
  --bd-brand: #5e6ad2;
  --bd-heading: #121213;
  --bd-on-brand: #ffffff;
  --bd-text: #121213;
  --bd-text-muted: #6b6f76;
  --bd-border: #e5e6e9;
  --bd-card: #ffffff;
  --bd-background: #f7f8f8;
  --bd-muted: #f1f2f4;
  --bd-fd-background: #f7f8f8;
  --bd-fd-muted: #f1f2f4;
  --bd-fd-popover: #ffffff;
  --bd-fd-card: #ffffff;
  --bd-fd-secondary: #f4f5f6;
  --bd-fd-accent: #eceef1;
  --bd-fd-ring: color-mix(in oklab, var(--brand) 35%, transparent);
  --bd-fd-sidebar-muted: #f1f2f4;
  --bd-fd-sidebar-secondary: #f4f5f6;
  --bd-code-text: var(--bd-text);
  --bd-code-border: #dcdde1;
  --bd-inline-code-bg: #f1f2f4;
  --bd-pre-bg: #ffffff;
  --shiki-light-bg: var(--bd-pre-bg);
  --shiki-dark-bg: var(--bd-pre-bg);
}

`

const byId = new Map(manifest.css.sections.map((s) => [s.id, s]))
for (const [id, content] of [
  ['preset-night', night],
  ['preset-day', day],
]) {
  const section = byId.get(id)
  if (!section) throw new Error(`missing section: ${id}`)
  section.content = content
}

// Inter-first UI stack (Linear's workhorse font); bundled fallback stays.
const primitives = byId.get('primitives')
primitives.content = primitives.content.replace(
  /--font-ui\s*:[^;]+;/,
  `--font-ui: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;`,
)

// Linear geometry: 6px controls, 10px cards (replaces the VS Code 2/4px edit).
const scales = byId.get('scales')
for (const [name, value] of [
  ['--radius', '0.5rem'],
  ['--radius-control', '0.375rem'],
  ['--radius-card', '0.625rem'],
]) {
  const re = new RegExp(`(${name.replace(/[-]/g, '\\-')}\\s*:)([^;]+)(;)`)
  if (!re.test(scales.content)) throw new Error(`missing token in scales: ${name}`)
  scales.content = scales.content.replace(re, (_m, pre, _old, post) => `${pre} ${value}${post}`)
}

writeFileSync(manifestPath, JSON.stringify(manifest, null, 2) + '\n')
console.log('manifest updated: Linear night/day, Inter-first, 6/10px radii')
