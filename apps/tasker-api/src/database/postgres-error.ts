export type PostgresErrorMetadata = {
  code: string;
  constraint: string | null;
};

export const postgresErrorMetadata = (
  error: unknown,
): PostgresErrorMetadata | null => {
  let candidate = error;
  const seen = new Set<object>();
  for (let depth = 0; depth < 8; depth += 1) {
    if (typeof candidate !== "object" || candidate === null) return null;
    if (seen.has(candidate)) return null;
    seen.add(candidate);
    const record = candidate as Record<string, unknown>;
    if (typeof record.code === "string") {
      return {
        code: record.code,
        constraint:
          typeof record.constraint === "string" ? record.constraint : null,
      };
    }
    candidate = record.cause;
  }
  return null;
};

export const postgresErrorCode = (error: unknown): string | null =>
  postgresErrorMetadata(error)?.code ?? null;
