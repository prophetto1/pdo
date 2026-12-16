# OpenAgents Project Files viewer — P1 provenance

Source: [OpenAgents](https://github.com/openagents-org/openagents) at commit
`4d8890c382ae0951ee29090ace8d292232099a3c`. [Upstream tree](https://github.com/openagents-org/openagents/tree/4d8890c382ae0951ee29090ace8d292232099a3c)
· [File-level source map](source-map.json)

The upstream root applies the [Apache License 2.0](../../../third-party/openagents/LICENSE.Apache-2.0)
to the Workspace packages. The P1 viewer is an adaptation of the Workspace
Files components; PDO's project ACL, library asset IDs, database schema, object
storage (R2) custody and API envelope remain authoritative. Donor sharing, ACL,
event bus, storage backend, schema and live HTML preview code were not copied.

## Adapted files (frontend)

| Donor path under `workspace/frontend/` | Donor SHA-256 | PDO destination |
| --- | --- | --- |
| `components/files/file-types.ts` | `bcd38e4c80232d3e8499dc32215d4d0f57285850eea661d23c2451b719c367d8` | `apps/web/src/components/library/project-files/file-types.ts` |
| `components/files/file-tiles.tsx` | `8e9b5ecb46411773978e523568326125b56325d6f6fbca17692785ad8fce8e63` | `apps/web/src/components/library/project-files/file-icons.tsx` |
| `components/files/file-paths.ts` | `ee674afccd39fe1796696838491f990c6f8aef0fa1653a939adbfc0840a333b9` | `apps/web/src/components/library/project-files/file-paths.ts` |
| `components/files/preview-load.ts` | `3505ac30e5a07ce05f5683ea988e8576cb293e5dbceee9f67c37b3a6ab171da1` | `apps/web/src/components/library/project-files/preview-load.ts` |
| `components/files/preview-stages.tsx` | `43687600c5407c022ea649ebc762bb8192acccd3c41123917993d22b72db5b96` | `apps/web/src/components/library/project-files/preview-stages.tsx` |
| `components/files/docx-stage.tsx` | `70690e2786646b1eb705d009b6219cfec0b5dd5d3ce225fda1f40f5c5fd79ae8` | `apps/web/src/components/library/project-files/docx-stage.tsx` |
| `components/files/sheet-stage.tsx` | `805d5b2d1f58b7899ad9480337e52bb0202055b35fe86244183ce08036072546` | `apps/web/src/components/library/project-files/sheet-stage.tsx` |
| `components/files/image-stage.tsx` | `8ee8ac663c6707db30b0cb59891663c5e3f7a87993136a55eb8c1cc6914eb9c5` | `apps/web/src/components/library/project-files/image-stage.tsx` |
| `components/files/image-fit.ts` | `319b4d8dcf8ef95c4347930b3eb748e48c57102646bf0c09d5883506657e27c7` | `apps/web/src/components/library/project-files/image-fit.ts` |
| `components/files/viewer-chrome.tsx` | `56693fc168c26dd57e4939fccbe8099ea1b037043a16f8502adeb658cafe1b98` | `apps/web/src/components/library/project-files/viewer-chrome.tsx` |
| `components/files/use-preview-content.ts` | `c410af2c5c238ca861bc57bd1000097972dea91b4b8595dad3beb73f3b2f20bf` | `apps/web/src/components/library/project-files/use-preview-content.ts` |
| `components/files/file-preview-body.tsx` | `de064cc542af7e91e7db71e65c7df0625b87f00e9d20a81c946dd630d19c9d7c` | `apps/web/src/components/library/project-files/file-preview-body.tsx` |
| `components/files/file-preview-actions.tsx` | `2bff3ae9ba93d2729ab79372d35dfc33e7f14359932b695215c4841dfa18f5e2` | `apps/web/src/components/library/project-files/file-preview-actions.tsx` |
| `components/files/file-preview.tsx` | `c04167c928af64441fb077f2a9d44ee1e48a0fb1c2b7fdbbf289f674e59edd37` | `apps/web/src/components/library/project-files/file-preview.tsx` |

Adaptations: donor i18n keys replaced with PDO literals and PDO `Button`,
`Empty`, `Spinner`, `cn` and design tokens; data loading replaced with PDO's
project-authorized `library-api.ts` content GET and AbortController; P1 is
read-only (no markdown editor, share, delete, sibling navigation, HTML/web or
xlsx/audio/video stages); SVG and remote Markdown images are never loaded
inline. Text rendering is capped at `MAX_RENDERED_TEXT_LINES` and CSV/TSV at
`MAX_SHEET_ROWS` / `MAX_SHEET_COLUMNS`. `P1` replaces the donor markdown
renderer with PDO's installed Streamdown wrapper
(`project-files/markdown-content.tsx`) in static mode with raw HTML skipped and
a safe `img` component; GFM/HTML/remote-image parity is checked by the P1
browser fixture.

## Fixtures copied from donor

| Donor path | Donor SHA-256 | PDO destination |
| --- | --- | --- |
| `workspace/frontend/components/files/fixtures/preview.docx` | `a656586def38afc6a90d09d40edb02b19f8faa4d6453d9d28ddf69f2eaaa1e65` | `tests/e2e/fixtures/project-files/table.docx` |

Other P1 E2E fixtures (`gfm.md`, `sample.pdf`, `data.csv`, `pixel.png`,
`unsupported.bin`, `oversize.txt`, `many-lines.txt`, `wide.csv`) are synthetic
PDO test data.

## Backend adaptation

`services/api/app/routes/library.py` adds a project-authorized content GET. The
response header, attachment filename and bounded read logic were adapted from
`workspace/backend/app/routers/files.py` (SHA-256 `bcdd79d0607a2c4cf778ef7acac17f00037fc5497de0522922d103325162f077`,
Apache-2.0), using PDO's `resolve_project_context`, `library_db.get_asset`,
`R2ObjectStorage.head_object` and the new bounded
`R2ObjectStorage.read_object_bounded` method. No donor auth, storage, event or
database code was copied.


## Visual-criteria donor components (added per PDO-FILES-VISUAL-ACCEPTANCE-12)

The Quiet Workroom Files acceptance also requires these pinned Workspace
components (all Apache-2.0, same upstream commit). Their target paths are
recorded here when the visual owner lands the extracted dock list:

| Donor path under `workspace/frontend/` | Donor SHA-256 | Symbols |
| --- | --- | --- |
| `components/files/file-grid-items.tsx` | `714a282ba0b596f7cfb357a05f6d1117110a2c01931a6a95d1105e764dc19fdc` | `FileListHeading`, `FileListRow` |
| `components/files/file-grid-filters.tsx` | `52cc39df74728709406cfc30aef7a6e0c84e80669288a277c900841ed62707b9` | `FileGridFilters`, `FileFilterCategory` |
| `components/files/file-list.tsx` | `f700103a4998c4c16ea2a87ec8b17eb175e551f2502d9db0cc14d995eed06c17` | `FileList`, `PanelSection` |
