import {createHash} from "node:crypto"

function canonicalValue(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(canonicalValue)
  if (value === null || typeof value !== "object") return value
  return Object.fromEntries(
    Object.entries(value)
      .sort(([left], [right]) => Buffer.compare(Buffer.from(left, "utf8"), Buffer.from(right, "utf8")))
      .map(([key, nested]) => [key, canonicalValue(nested)]),
  )
}

export function bytewiseCompare(left: string, right: string): number {
  return Buffer.compare(Buffer.from(left, "utf8"), Buffer.from(right, "utf8"))
}

export function stableJsonText(value: unknown): string {
  return `${JSON.stringify(canonicalValue(value), null, 2)}\n`
}

export function sha256Bytes(value: string | Buffer): string {
  return createHash("sha256").update(value).digest("hex")
}

export function modelsDevCatalogRevision(donorCommit: string, catalogSha256: string): string {
  return `modelsdev:${donorCommit}:pdo-v1:${catalogSha256}`
}
