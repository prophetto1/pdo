# Untitled UI (alongside shadcn)

Untitled UI React components are vendored into this app via the official CLI. They
live next to shadcn primitives — not as a replacement.

## Layout

| Path | Role |
| --- | --- |
| `src/components/ui/` | shadcn primitives (Button, Card, Tabs, …) |
| `src/components/untitled/base/` | Untitled base components (buttons, inputs, select, …) |
| `src/components/untitled/application/` | Untitled application patterns (pagination, tables, …) |
| `src/utils/cx.ts` | Untitled `cx()` / `sortCx()` helpers |
| `src/lib/untitled/cx.ts` | Alternate `cx()` helper (same API) |
| `src/styles/untitledui-theme.css` | Untitled Tailwind `@theme` tokens (from OSS repo) |
| `untitledui.components.json` | CLI alias config (separate from shadcn `components.json`) |

## Dependencies

- `@untitledui/icons`
- `react-aria-components`
- `tailwindcss-react-aria-components`
- `tailwindcss-animate`

## Add a component

From `apps/web`:

```bash
pnpm run untitledui:add <component-name>
```

After adding, if the CLI drops files under `src/components/base` or
`src/components/application`, move them under `src/components/untitled/` and
rewrite imports to `@/components/untitled/...`.

## Usage rule

- **shadcn** — shell primitives, forms, dialogs already in the product.
- **Untitled** — application chrome (table card footers, pagination, filter bars,
  page headers) when the Untitled pattern is the reference.

Do not import Untitled base `Button` on pages that already use shadcn `Button`
unless you are inside an Untitled composite component.