import {
  File as FileIcon,
  FileArchive,
  FileCode,
  FileSpreadsheet,
  FileText,
  Globe,
  Image as ImageIcon,
  Music,
  Presentation,
  Video,
  type LucideIcon,
} from 'lucide-react'

/* Adapted from OpenAgents workspace/frontend/components/files/file-types.ts
 * (commit 4d8890c382ae0951ee29090ace8d292232099a3c, Apache-2.0).
 * See apps/web/third-party/openagents/project-files/PROVENANCE.md.
 *
 * Every library asset collapses to one of these kinds. The kind decides the
 * glyph, the accent colour, and which preview stage renders it. */

export type FileKind =
  | 'pdf'
  | 'doc'
  | 'sheet'
  | 'slides'
  | 'markdown'
  | 'text'
  | 'code'
  | 'image'
  | 'audio'
  | 'video'
  | 'web'
  | 'archive'
  | 'unknown'

export interface FileTypeMeta {
  kind: FileKind
  label: string
  icon: LucideIcon
  color: string
}

export const FILE_TYPES: Record<FileKind, FileTypeMeta> = {
  pdf: { kind: 'pdf', label: 'PDF', icon: FileText, color: '#dc2626' },
  doc: { kind: 'doc', label: 'Document', icon: FileText, color: '#2563eb' },
  sheet: { kind: 'sheet', label: 'Spreadsheet', icon: FileSpreadsheet, color: '#16a34a' },
  slides: { kind: 'slides', label: 'Presentation', icon: Presentation, color: '#ea580c' },
  markdown: { kind: 'markdown', label: 'Markdown', icon: FileText, color: '#7c3aed' },
  text: { kind: 'text', label: 'Text', icon: FileIcon, color: '#64748b' },
  code: { kind: 'code', label: 'Code', icon: FileCode, color: '#0891b2' },
  image: { kind: 'image', label: 'Image', icon: ImageIcon, color: '#db2777' },
  audio: { kind: 'audio', label: 'Audio', icon: Music, color: '#9333ea' },
  video: { kind: 'video', label: 'Video', icon: Video, color: '#dc2626' },
  web: { kind: 'web', label: 'Web page', icon: Globe, color: '#0d9488' },
  archive: { kind: 'archive', label: 'Archive', icon: FileArchive, color: '#b45309' },
  unknown: { kind: 'unknown', label: 'File', icon: FileIcon, color: '#64748b' },
}

/** Extension -> kind. Extensions win over content type: uploads routinely
 * arrive as application/octet-stream, and the name is what the user sees. */
const EXTENSION_KINDS: Record<string, FileKind> = {
  pdf: 'pdf',

  doc: 'doc', docx: 'doc', odt: 'doc', rtf: 'doc', pages: 'doc',

  xls: 'sheet', xlsx: 'sheet', xlsm: 'sheet', ods: 'sheet', csv: 'sheet', tsv: 'sheet', numbers: 'sheet',

  ppt: 'slides', pptx: 'slides', odp: 'slides', key: 'slides',

  md: 'markdown', markdown: 'markdown', mdx: 'markdown',

  txt: 'text', log: 'text', text: 'text',

  js: 'code', mjs: 'code', cjs: 'code', jsx: 'code', ts: 'code', tsx: 'code',
  py: 'code', rb: 'code', rs: 'code', go: 'code', java: 'code', kt: 'code',
  c: 'code', h: 'code', cpp: 'code', hpp: 'code', cs: 'code', swift: 'code',
  php: 'code', sh: 'code', bash: 'code', zsh: 'code', sql: 'code', r: 'code',
  json: 'code', yaml: 'code', yml: 'code', toml: 'code', xml: 'code',
  ini: 'code', cfg: 'code', conf: 'code', env: 'code',
  css: 'code', scss: 'code', less: 'code', vue: 'code', svelte: 'code', ipynb: 'code',

  png: 'image', jpg: 'image', jpeg: 'image', gif: 'image', webp: 'image',
  svg: 'image', bmp: 'image', ico: 'image', avif: 'image', heic: 'image', tiff: 'image',

  mp3: 'audio', wav: 'audio', ogg: 'audio', m4a: 'audio', flac: 'audio', aac: 'audio', opus: 'audio',

  mp4: 'video', mov: 'video', avi: 'video', webm: 'video', mkv: 'video', m4v: 'video',

  html: 'web', htm: 'web', url: 'web',

  zip: 'archive', tar: 'archive', gz: 'archive', tgz: 'archive',
  rar: 'archive', '7z': 'archive', bz2: 'archive', xz: 'archive',
}

/** Lowercased extension without the dot — '' when the name has none. */
export function extensionOf(filename: string): string {
  const base = filename.split('/').pop() || filename
  const idx = base.lastIndexOf('.')
  if (idx <= 0 || idx === base.length - 1) return ''
  return base.slice(idx + 1).toLowerCase()
}

/** Resolve a file to its kind — extension first, content type as the fallback. */
export function getFileKind(contentType: string | undefined, filename: string): FileKind {
  const name = filename || ''
  if (/^https?:\/\//i.test(name)) return 'web'

  const byExtension = EXTENSION_KINDS[extensionOf(name)]
  if (byExtension) return byExtension

  const ct = (contentType || '').split(';')[0].trim().toLowerCase()
  if (ct.startsWith('image/')) return 'image'
  if (ct.startsWith('audio/')) return 'audio'
  if (ct.startsWith('video/')) return 'video'
  if (ct === 'application/pdf') return 'pdf'
  if (ct === 'text/html') return 'web'
  if (ct === 'text/markdown') return 'markdown'
  if (ct === 'text/csv' || ct.includes('spreadsheet') || ct.includes('excel')) return 'sheet'
  if (ct.includes('presentation') || ct.includes('powerpoint')) return 'slides'
  if (ct.includes('word') || ct === 'application/rtf') return 'doc'
  if (ct.includes('zip') || ct.includes('compressed') || ct.includes('tar')) return 'archive'
  if (ct.includes('json') || ct.includes('javascript') || ct.includes('xml') || ct.includes('yaml')) return 'code'
  if (ct.startsWith('text/')) return 'text'

  return 'unknown'
}

export function getFileTypeMeta(contentType: string | undefined, filename: string): FileTypeMeta {
  return FILE_TYPES[getFileKind(contentType, filename)]
}

export type FileFilterGroup =
  | 'documents'
  | 'pdf'
  | 'sheets'
  | 'slides'
  | 'images'
  | 'audio'
  | 'video'
  | 'code'
  | 'web'
  | 'archives'
  | 'other'

export interface FileFilterGroupMeta {
  id: FileFilterGroup
  label: string
  kinds: FileKind[]
  icon: LucideIcon
  color: string
}

export const FILE_FILTER_GROUPS: FileFilterGroupMeta[] = [
  { id: 'web', label: 'Web', kinds: ['web'], icon: Globe, color: '#0d9488' },
  { id: 'documents', label: 'Documents', kinds: ['doc', 'markdown', 'text'], icon: FileText, color: '#2563eb' },
  { id: 'pdf', label: 'PDF', kinds: ['pdf'], icon: FileText, color: '#dc2626' },
  { id: 'sheets', label: 'Spreadsheets', kinds: ['sheet'], icon: FileSpreadsheet, color: '#16a34a' },
  { id: 'slides', label: 'Presentations', kinds: ['slides'], icon: Presentation, color: '#ea580c' },
  { id: 'images', label: 'Images', kinds: ['image'], icon: ImageIcon, color: '#db2777' },
  { id: 'audio', label: 'Audio', kinds: ['audio'], icon: Music, color: '#9333ea' },
  { id: 'video', label: 'Video', kinds: ['video'], icon: Video, color: '#dc2626' },
  { id: 'code', label: 'Code', kinds: ['code'], icon: FileCode, color: '#0891b2' },
  { id: 'archives', label: 'Archives', kinds: ['archive'], icon: FileArchive, color: '#b45309' },
  { id: 'other', label: 'Other', kinds: ['unknown'], icon: FileIcon, color: '#64748b' },
]

const KIND_TO_GROUP = FILE_FILTER_GROUPS.reduce((acc, group) => {
  for (const kind of group.kinds) acc[kind] = group.id
  return acc
}, {} as Record<FileKind, FileFilterGroup>)

export function getFileFilterGroup(contentType: string | undefined, filename: string): FileFilterGroup {
  return KIND_TO_GROUP[getFileKind(contentType, filename)]
}

/** Short uppercase badge for a file — 'PDF', 'PNG', etc. */
export function getFileExtensionLabel(filename: string): string {
  if (filename.endsWith('.webproject.zip') || /^https?:\/\//i.test(filename)) return 'WEB'
  if (filename.endsWith('.livepreview.json')) return 'LIVE'
  const ext = extensionOf(filename)
  return ext ? ext.slice(0, 4).toUpperCase() : 'FILE'
}
