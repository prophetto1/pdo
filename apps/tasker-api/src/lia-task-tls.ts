/** Protected startup material and a separate TLS-only task listener. */
import {
  createPrivateKey,
  createPublicKey,
  X509Certificate,
  type JsonWebKey,
} from "node:crypto";
import { constants, type Stats } from "node:fs";
import { lstat, open } from "node:fs/promises";
import { createServer } from "node:https";
import { isIP } from "node:net";
import { dirname, isAbsolute, resolve } from "node:path";
import { z } from "zod";
import { createTaskAssertionVerifier } from "./lia-task-authority.js";
import type { createLiaTaskCoordinator } from "./lia-task-command.js";
import { createLiaTaskHttpHandler } from "./lia-task-http.js";
import type { NativeTaskTelemetry } from "./lia-task-telemetry.js";
import type { LiaTaskPrivateConfig } from "./runtime-config.js";

type FileKind = "key" | "certificate" | "verifiers";
export type LiaTaskMaterialReader = (
  path: string,
  kind: FileKind,
) => Promise<Buffer>;
const invalid = () => new Error("Invalid private task TLS configuration");

function requireValue(value: unknown): asserts value {
  if (!value) throw invalid();
}

function identity(a: Stats, b: Stats) {
  return (
    a.dev === b.dev && a.ino === b.ino && a.uid === b.uid && a.mode === b.mode
  );
}

/** Linux protected store only. All fixtures passed here contain nonsecret bytes. */
export const readProtectedTaskFile: LiaTaskMaterialReader = async (
  path,
  kind,
) => {
  try {
    requireValue(
      process.platform === "linux" && typeof process.geteuid === "function",
    );
    requireValue(isAbsolute(path) && path === resolve(path));
    const uid = process.geteuid();
    const trusted = (stat: Stats) =>
      (stat.uid === 0 || stat.uid === uid) &&
      (stat.mode & 0o022) === 0 &&
      !stat.isSymbolicLink();
    const parents: Array<{ path: string; stat: Stats }> = [];
    for (let parent = dirname(path); ; parent = dirname(parent)) {
      const stat = await lstat(parent);
      requireValue(stat.isDirectory() && trusted(stat));
      parents.push({ path: parent, stat });
      if (parent === dirname(parent)) break;
    }
    const before = await lstat(path);
    requireValue(before.isFile() && trusted(before));
    if (kind === "key") requireValue((before.mode & 0o077) === 0);
    const cap = kind === "key" ? 16_384 : 65_536;
    requireValue(before.size > 0 && before.size <= cap);
    const file = await open(path, constants.O_RDONLY | constants.O_NOFOLLOW);
    try {
      const descriptor = await file.stat();
      requireValue(identity(before, descriptor) && descriptor.isFile());
      const buffer = Buffer.alloc(cap + 1);
      let size = 0;
      while (size <= cap) {
        const { bytesRead } = await file.read(
          buffer,
          size,
          cap + 1 - size,
          null,
        );
        if (bytesRead === 0) break;
        size += bytesRead;
      }
      requireValue(size > 0 && size <= cap);
      const after = await file.stat();
      const named = await lstat(path);
      requireValue(
        identity(before, after) && identity(before, named) && trusted(named),
      );
      requireValue(
        after.size === size &&
          before.size === size &&
          before.mtimeMs === after.mtimeMs &&
          before.ctimeMs === after.ctimeMs,
      );
      for (const parent of parents) {
        const current = await lstat(parent.path);
        requireValue(
          current.isDirectory() &&
            trusted(current) &&
            identity(parent.stat, current),
        );
      }
      return Buffer.from(buffer.subarray(0, size));
    } finally {
      await file.close();
    }
  } catch {
    throw invalid(); // Never retain filesystem paths, material or crypto causes.
  }
};

const manifestSchema = z
  .object({
    lane: z.string().regex(/^[a-z0-9][a-z0-9-]{0,62}$/),
    keys: z
      .array(
        z
          .object({
            kid: z.string().regex(/^[A-Za-z0-9._-]{1,128}$/),
            publicJwk: z.record(z.unknown()),
            validFrom: z
              .number()
              .int()
              .nonnegative()
              .refine(Number.isSafeInteger),
            validUntil: z
              .number()
              .int()
              .nonnegative()
              .refine(Number.isSafeInteger),
          })
          .strict(),
      )
      .min(1)
      .max(2),
  })
  .strict();

export type LiaTaskTrustWarning = Readonly<{
  event: "lia.tasks.trust.expiring";
  kind: "leaf" | "signing_key";
  kid?: string;
  remaining_days: number;
}>;

export async function prepareLiaTaskTls(
  config: LiaTaskPrivateConfig,
  readMaterial: LiaTaskMaterialReader = readProtectedTaskFile,
  options: {
    now?: () => Date;
    warn?: (event: LiaTaskTrustWarning) => void;
  } = {},
) {
  try {
    const now = options.now ?? (() => new Date());
    const currentTime = () => {
      const ms = now().getTime();
      requireValue(Number.isFinite(ms));
      return ms;
    };
    requireValue(!isIP(config.serverName) && config.serverName.length <= 253);
    requireValue(
      config.serverName
        .split(".")
        .every((label) => /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(label)),
    );
    const [keyBytes, certificate, manifestBytes] = await Promise.all([
      readMaterial(config.keyPath, "key"),
      readMaterial(config.certificatePath, "certificate"),
      readMaterial(config.verifierPath, "verifiers"),
    ]);
    // The injectable reader substitutes I/O only; every byte still gets validated.
    requireValue(keyBytes.length > 0 && keyBytes.length <= 16_384);
    requireValue(certificate.length > 0 && certificate.length <= 65_536);
    requireValue(manifestBytes.length > 0 && manifestBytes.length <= 65_536);
    const text = new TextDecoder("utf-8", {
      fatal: true,
      ignoreBOM: true,
    }).decode(manifestBytes);
    const decoded: unknown = JSON.parse(text);
    requireValue(JSON.stringify(decoded) === text.replace(/\n$/, ""));
    const manifest = manifestSchema.parse(decoded);
    requireValue(manifest.lane === config.lane);
    const privateKey = createPrivateKey(keyBytes);
    const leaf = new X509Certificate(certificate);
    requireValue(!leaf.ca && leaf.checkPrivateKey(privateKey));
    requireValue(
      leaf.checkHost(config.serverName, {
        subject: "never",
        wildcards: false,
      }) !== undefined,
    );
    requireValue(leaf.keyUsage?.includes("1.3.6.1.5.5.7.3.1"));
    const validFrom = leaf.validFromDate.getTime();
    const validUntil = leaf.validToDate.getTime();
    requireValue(
      validUntil > validFrom && validUntil - validFrom <= 90 * 86_400_000,
    );
    const trustCurrent = () => {
      try {
        const time = currentTime();
        return time >= validFrom && time < validUntil;
      } catch {
        return false;
      }
    };
    requireValue(trustCurrent());
    for (const entry of manifest.keys) {
      const second = Math.floor(currentTime() / 1000);
      requireValue(entry.validFrom <= second && second < entry.validUntil);
      // The engine must never share its TLS private key with the API signer.
      const publicKey = createPublicKey({
        key: entry.publicJwk as JsonWebKey,
        format: "jwk",
      });
      requireValue(!publicKey.equals(leaf.publicKey));
    }
    const verify = await createTaskAssertionVerifier({
      lane: config.lane,
      keys: manifest.keys,
      now,
    });
    const warn =
      options.warn ??
      ((event: LiaTaskTrustWarning) => console.warn(JSON.stringify(event)));
    const warnExpiry = () => {
      const time = currentTime();
      for (const item of [
        { kind: "leaf" as const, until: validUntil },
        ...manifest.keys.map((key) => ({
          kind: "signing_key" as const,
          kid: key.kid,
          until: key.validUntil * 1000,
        })),
      ]) {
        if (item.until - time <= 7 * 86_400_000) {
          try {
            warn(
              Object.freeze({
                event: "lia.tasks.trust.expiring",
                kind: item.kind,
                ...("kid" in item ? { kid: item.kid } : {}),
                remaining_days: Math.max(
                  0,
                  Math.floor((item.until - time) / 86_400_000),
                ),
              }),
            );
          } catch {
            /* Logging cannot grant or break request authority. */
          }
        }
      }
    };
    return {
      createServer(execute: ReturnType<typeof createLiaTaskCoordinator>, telemetry?: NativeTaskTelemetry) {
        requireValue(trustCurrent());
        const handler = createLiaTaskHttpHandler({
          verify,
          execute,
          trustCurrent,
          telemetry,
        });
        const server = createServer(
          {
            key: keyBytes,
            cert: certificate,
            minVersion: "TLSv1.3",
            requestCert: false,
            handshakeTimeout: 1_000,
            maxHeaderSize: 16_384,
            headersTimeout: 2_000,
            requestTimeout: 3_000,
            connectionsCheckingInterval: 500,
            keepAliveTimeout: 1_000,
          },
          handler.handle,
        );
        server.maxConnections = 32;
        server.on("checkContinue", handler.handle);
        server.on("checkExpectation", handler.handle);
        server.on("upgrade", (_request, socket) => socket.destroy());
        server.on("connect", (_request, socket) => socket.destroy());
        // No error event ever logs TLS material or attacker-controlled HTTP bytes.
        server.on("clientError", (_error, socket) => socket.destroy());
        server.on("tlsClientError", (_error, socket) => socket.destroy());
        warnExpiry();
        const expiryTimer = setInterval(warnExpiry, 3_600_000);
        expiryTimer.unref();
        server.once("close", () => clearInterval(expiryTimer));
        return {
          server,
          stopAdmission: handler.stopAdmission,
          drain: handler.drain,
        };
      },
    };
  } catch {
    throw invalid();
  }
}
