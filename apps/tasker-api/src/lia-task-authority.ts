/**
 * Cryptographic admission for the private listener. Current permission still
 * requires the typed request and the coordinator's locked authority transaction.
 */
import { createHash, timingSafeEqual } from "node:crypto";
import { importJWK, jwtVerify, type JWK } from "jose";
import { z } from "zod";

const MAX_ASSERTION_BYTES = 8 * 1024;
const MAX_PRIVATE_BODY_BYTES = 6 * 1024 * 1024;
const CLOCK_SKEW_SECONDS = 2;
const UUID_PATTERN =
  "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}";
const uuid = z.string().regex(new RegExp(`^${UUID_PATTERN}$`));
const uuid4 = z
  .string()
  .regex(
    /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/,
  );
const kid = z.string().regex(/^[A-Za-z0-9._-]{1,128}$/);
const publicId = z
  .string()
  .refine((value) => [...value].length >= 1 && [...value].length <= 80);
const seconds = z.number().int().nonnegative().refine(Number.isSafeInteger);

const operations = {
  lia_tasks_read_board_v1: { suffix: "board/read", access: "read" },
  lia_tasks_read_task_v1: { suffix: "task/read", access: "read" },
  lia_tasks_create_task_v1: { suffix: "task/create", access: "write" },
  lia_tasks_patch_task_v1: { suffix: "task/patch", access: "write" },
  lia_tasks_read_activity_v1: { suffix: "activity/read", access: "read" },
  lia_tasks_read_command_v1: { suffix: "command/read", access: "read" },
} as const;

const headerSchema = z
  .object({
    alg: z.literal("EdDSA"),
    typ: z.literal("lia-task-authority+jwt"),
    kid,
  })
  .strict();
const claimsSchema = z
  .object({
    iss: z.string(),
    aud: z.string(),
    iat: seconds,
    nbf: seconds,
    exp: seconds,
    jti: uuid4,
    request_id: uuid4,
    sub: z.string().regex(new RegExp(`^user:${UUID_PATTERN}$`)),
    principal_kind: z.literal("user"),
    credential_kind: z.enum(["user_session", "user_api_key"]),
    credential_id: uuid,
    organization_id: uuid,
    organization_public_id: publicId,
    project_internal_id: uuid,
    project_id: publicId,
    operation_id: z.enum([
      "lia_tasks_read_board_v1",
      "lia_tasks_read_task_v1",
      "lia_tasks_create_task_v1",
      "lia_tasks_patch_task_v1",
      "lia_tasks_read_activity_v1",
      "lia_tasks_read_command_v1",
    ]),
    access: z.enum(["read", "write"]),
    http_method: z.literal("POST"),
    http_path: z.string(),
    body_sha256: z.string().regex(/^[0-9a-f]{64}$/),
    command_id: uuid4.optional(),
    traceparent: z.string().nullable(),
  })
  .strict();

const publicKeySchema = z
  .object({
    kty: z.literal("OKP"),
    crv: z.literal("Ed25519"),
    x: z.string(),
    kid: kid.optional(),
    alg: z.literal("EdDSA").optional(),
    use: z.literal("sig").optional(),
    key_ops: z.tuple([z.literal("verify")]).optional(),
    ext: z.boolean().optional(),
  })
  .strict();

export type LiaTaskAssertionClaims = Readonly<z.infer<typeof claimsSchema>>;
type FailureReason =
  "invalid_assertion" | "invalid_signature" | "invalid_binding" | "expired";

export class LiaTaskAssertionError extends Error {
  constructor(readonly reason: FailureReason) {
    super("Invalid private task assertion");
    this.name = "LiaTaskAssertionError";
  }
}

function requireValue(
  condition: unknown,
  reason: FailureReason = "invalid_assertion",
): asserts condition {
  if (!condition) throw new LiaTaskAssertionError(reason);
}

function validUnicode(text: string): boolean {
  for (let index = 0; index < text.length; index += 1) {
    const unit = text.charCodeAt(index);
    if (unit >= 0xd800 && unit <= 0xdbff) {
      const next = text.charCodeAt(index + 1);
      if (!(next >= 0xdc00 && next <= 0xdfff)) return false;
      index += 1;
    } else if (unit >= 0xdc00 && unit <= 0xdfff) return false;
  }
  return true;
}

function decodeSegment(segment: string): Buffer {
  requireValue(/^[A-Za-z0-9_-]+$/.test(segment));
  const bytes = Buffer.from(segment, "base64url");
  requireValue(bytes.toString("base64url") === segment);
  return bytes;
}

function utf8(bytes: Uint8Array): string {
  // Preserve a BOM so a later strict JSON parser can reject it, not silently drop it.
  return new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(
    bytes,
  );
}

function scalarObject(segment: string): unknown {
  const text = utf8(decodeSegment(segment));
  const value: unknown = JSON.parse(text);
  requireValue(
    value !== null && typeof value === "object" && !Array.isArray(value),
  );
  for (const [name, item] of Object.entries(value)) {
    requireValue(validUnicode(name));
    requireValue(
      item === null || ["string", "number", "boolean"].includes(typeof item),
    );
    if (typeof item === "string") requireValue(validUnicode(item));
  }
  // JSON.parse checks grammar; this flat protocol additionally forbids duplicate
  // decoded property names, including names written with JSON Unicode escapes.
  const seen = new Set<string>();
  const strings = /"(?:[^"\\]|\\[\s\S])*"/g;
  for (const match of text.matchAll(strings)) {
    if (!/^\s*:/.test(text.slice(match.index! + match[0].length))) continue;
    const name: string = JSON.parse(match[0]);
    requireValue(!seen.has(name));
    seen.add(name);
  }
  return value;
}

function validTraceparent(value: string | null): boolean {
  if (value === null) return true;
  const match = /^00-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}$/.exec(value);
  return Boolean(match && !/^0+$/.test(match[1]!) && !/^0+$/.test(match[2]!));
}

function checkedNow(now: () => Date): Date {
  const value = now();
  requireValue(value instanceof Date && Number.isFinite(value.getTime()));
  return value;
}

function assertCurrent(claims: LiaTaskAssertionClaims, now: Date): void {
  const current = Math.floor(now.getTime() / 1000);
  requireValue(claims.nbf === claims.iat && claims.exp === claims.iat + 30);
  requireValue(claims.iat <= current + CLOCK_SKEW_SECONDS, "expired");
  requireValue(claims.exp > current - CLOCK_SKEW_SECONDS, "expired");
}

export interface PrivateTaskAssertionInput {
  authority: string;
  method: string;
  /** Raw pathname plus query, never a framework pathname that has dropped search. */
  requestTarget: string;
  contentType: string;
  contentEncoding?: string;
  traceparent?: string;
  body: Uint8Array;
}

export interface VerifiedTaskAssertion {
  readonly claims: LiaTaskAssertionClaims;
  /** Immutable snapshot; the future handler must parse/validate its operation DTO. */
  readonly bodyText: string;
  /** Call after authority/command lock waits and immediately before the first write. */
  assertCurrent(): void;
}

export interface TaskAssertionVerifierOptions {
  lane: string;
  keys: ReadonlyArray<{
    kid: string;
    publicJwk: JWK;
    /** Integer UTC seconds. Runtime manifests require both; old fixtures omit both. */
    validFrom?: number;
    validUntil?: number;
  }>;
  now?: () => Date;
}

export function liaTaskOperationForTarget(target: string) {
  for (const [operationId, operation] of Object.entries(operations)) {
    if (target === `/internal/lia-tasks/v1/${operation.suffix}`)
      return operationId as keyof typeof operations;
  }
  return undefined;
}

/** Rejection-only data: deliberately cannot satisfy VerifiedTaskAssertion. */
export type UnverifiedTaskRefusalCorrelation = Readonly<{
  kind: "unverified_refusal_correlation";
  request_id: string;
  operation_id: keyof typeof operations;
  organization_public_id: string;
  project_id: string;
}>;

export function unverifiedTaskRefusalCorrelation(
  authority: string,
  requestTarget: string,
): UnverifiedTaskRefusalCorrelation | undefined {
  try {
    const operation = liaTaskOperationForTarget(requestTarget);
    requireValue(
      operation && Buffer.byteLength(authority) <= MAX_ASSERTION_BYTES,
    );
    const parts = authority.split(".");
    requireValue(parts.length === 3);
    headerSchema.parse(scalarObject(parts[0]!));
    requireValue(decodeSegment(parts[2]!).length === 64);
    const values = claimsSchema
      .pick({
        request_id: true,
        operation_id: true,
        organization_public_id: true,
        project_id: true,
      })
      .strip()
      .parse(scalarObject(parts[1]!));
    requireValue(values.operation_id === operation);
    requireValue(
      !values.organization_public_id.includes("\0") &&
        !values.project_id.includes("\0"),
    );
    return Object.freeze({ kind: "unverified_refusal_correlation", ...values });
  } catch {
    return undefined;
  }
}

export async function createTaskAssertionVerifier(
  options: TaskAssertionVerifierOptions,
) {
  const keys = new Map<
    string,
    {
      key: Awaited<ReturnType<typeof importJWK>>;
      validFrom?: number;
      validUntil?: number;
    }
  >();
  const lane = options.lane;
  const now = options.now ?? (() => new Date());
  try {
    requireValue(/^[a-z0-9][a-z0-9-]{0,62}$/.test(lane));
    requireValue(options.keys.length >= 1 && options.keys.length <= 2);
    // Validate and copy all key input before the first asynchronous key import.
    const configured = options.keys.map((entry) => {
      const identifier = kid.parse(entry.kid);
      const jwk = publicKeySchema.parse(entry.publicJwk);
      requireValue(jwk.kid === undefined || jwk.kid === identifier);
      requireValue(decodeSegment(jwk.x).length === 32);
      const { validFrom, validUntil } = entry;
      if (validFrom !== undefined || validUntil !== undefined) {
        seconds.parse(validFrom);
        seconds.parse(validUntil);
        requireValue(
          validUntil! > validFrom! && validUntil! - validFrom! <= 90 * 86_400,
        );
      }
      return { identifier, jwk, validFrom, validUntil };
    });
    requireValue(
      new Set(configured.map((entry) => entry.identifier)).size ===
        configured.length,
    );
    for (const entry of configured) {
      const key = await importJWK(entry.jwk, "EdDSA");
      requireValue(!(key instanceof Uint8Array) && key.type === "public");
      keys.set(entry.identifier, {
        key,
        validFrom: entry.validFrom,
        validUntil: entry.validUntil,
      });
    }
  } catch {
    throw new Error("Invalid private task verifier configuration");
  }

  return async (
    input: PrivateTaskAssertionInput,
  ): Promise<VerifiedTaskAssertion> => {
    try {
      const { authority, method, requestTarget, contentType, contentEncoding } =
        input;
      const traceparent = input.traceparent ?? null;
      requireValue(
        typeof authority === "string" &&
          Buffer.byteLength(authority, "utf8") <= MAX_ASSERTION_BYTES,
      );
      requireValue(
        input.body instanceof Uint8Array &&
          input.body.byteLength <= MAX_PRIVATE_BODY_BYTES,
      );
      const body = Buffer.from(input.body);
      requireValue(contentEncoding === undefined, "invalid_binding");
      requireValue(
        /^application\/json(?:;\s*charset=utf-8)?$/i.test(contentType),
        "invalid_binding",
      );
      const parts = authority.split(".");
      requireValue(parts.length === 3);
      const header = headerSchema.parse(scalarObject(parts[0]!));
      const claims = claimsSchema.parse(scalarObject(parts[1]!));
      requireValue(decodeSegment(parts[2]!).length === 64);
      const trusted = keys.get(header.kid);
      requireValue(trusted !== undefined);
      const operation = operations[claims.operation_id];
      requireValue(
        claims.iss === `urn:lia:${lane}:api` &&
          claims.aud === `urn:lia:${lane}:task-domain:v1`,
      );
      requireValue(claims.jti === claims.request_id);
      requireValue(
        claims.access === operation.access &&
          claims.http_path === `/internal/lia-tasks/v1/${operation.suffix}`,
      );
      requireValue(
        operation.access === "write"
          ? claims.command_id !== undefined
          : claims.command_id === undefined,
      );
      requireValue(
        method === "POST" && requestTarget === claims.http_path,
        "invalid_binding",
      );
      requireValue(
        validTraceparent(claims.traceparent) &&
          claims.traceparent === traceparent,
        "invalid_binding",
      );
      requireValue(
        timingSafeEqual(
          Buffer.from(claims.body_sha256, "hex"),
          createHash("sha256").update(body).digest(),
        ),
        "invalid_binding",
      );
      const currentDate = checkedNow(now);
      const checkKey = (date: Date) => {
        const second = Math.floor(date.getTime() / 1000);
        requireValue(
          trusted.validFrom === undefined || second >= trusted.validFrom,
          "expired",
        );
        requireValue(
          trusted.validUntil === undefined || second < trusted.validUntil,
          "expired",
        );
      };
      checkKey(currentDate);
      assertCurrent(claims, currentDate);
      try {
        await jwtVerify(authority, trusted.key, {
          algorithms: ["EdDSA"],
          typ: "lia-task-authority+jwt",
          issuer: `urn:lia:${lane}:api`,
          audience: `urn:lia:${lane}:task-domain:v1`,
          clockTolerance: CLOCK_SKEW_SECONDS,
          currentDate,
          requiredClaims: ["iss", "aud", "sub", "iat", "nbf", "exp", "jti"],
        });
      } catch {
        throw new LiaTaskAssertionError("invalid_signature");
      }
      const frozen = Object.freeze(claims);
      const recheck = () => {
        const current = checkedNow(now);
        checkKey(current);
        assertCurrent(frozen, current);
      };
      recheck();
      return Object.freeze({
        claims: frozen,
        bodyText: utf8(body),
        assertCurrent: recheck,
      });
    } catch (error) {
      if (error instanceof LiaTaskAssertionError) throw error;
      throw new LiaTaskAssertionError("invalid_assertion");
    }
  };
}
