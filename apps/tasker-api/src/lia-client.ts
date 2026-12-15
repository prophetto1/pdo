import type {
  TaskerAuthorizationContext,
  TaskerMembershipRole,
} from "./app.js";

interface LiaAuthorizationCodeRedeemerOptions {
  liaApiBaseUrl: string;
  fetchImpl?: typeof fetch;
}

interface LiaApiKeyContextResolverOptions
  extends LiaAuthorizationCodeRedeemerOptions {
  requestTimeoutMs?: number;
}

export type LiaApiKeyContextResolver = (
  apiKey: string,
  organizationPublicId: string,
  projectPublicId: string,
) => Promise<TaskerAuthorizationContext>;

export class LiaAuthorizationExchangeError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "LiaAuthorizationExchangeError";
    this.status = status;
  }
}

const membershipRoles = new Set<TaskerMembershipRole>([
  "owner",
  "editor",
  "viewer",
]);

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null;

const requiredString = (
  value: Record<string, unknown>,
  key: string,
): string => {
  const field = value[key];
  if (typeof field !== "string" || field.length === 0) {
    throw new LiaAuthorizationExchangeError(
      502,
      `Lia authorization response is missing ${key}.`,
    );
  }
  return field;
};

const parseContext = (payload: unknown): TaskerAuthorizationContext => {
  if (!isRecord(payload)) {
    throw new LiaAuthorizationExchangeError(
      502,
      "Lia authorization response is invalid.",
    );
  }

  const membershipRole = requiredString(payload, "membership_role");
  if (!membershipRoles.has(membershipRole as TaskerMembershipRole)) {
    throw new LiaAuthorizationExchangeError(
      502,
      "Lia authorization response has an invalid membership_role.",
    );
  }

  return {
    userId: requiredString(payload, "user_id"),
    organizationPublicId: requiredString(payload, "organization_public_id"),
    organizationInternalId: requiredString(payload, "organization_internal_id"),
    projectPublicId: requiredString(payload, "project_public_id"),
    projectInternalId: requiredString(payload, "project_internal_id"),
    membershipRole: membershipRole as TaskerMembershipRole,
  };
};

const errorDetail = async (response: Response): Promise<string> => {
  try {
    const payload: unknown = await response.json();
    if (isRecord(payload) && typeof payload.detail === "string") {
      return payload.detail;
    }
  } catch {
    // The status remains authoritative when Lia returns a non-JSON failure.
  }
  return `Lia authorization exchange failed with status ${response.status}.`;
};

export const createLiaAuthorizationCodeRedeemer = ({
  liaApiBaseUrl,
  fetchImpl = fetch,
}: LiaAuthorizationCodeRedeemerOptions) => {
  const baseUrl = liaApiBaseUrl.replace(/\/+$/, "");

  return async (
    authorizationCode: string,
  ): Promise<TaskerAuthorizationContext> => {
    const response = await fetchImpl(
      `${baseUrl}/api/tasker/authorization-codes/redeem`,
      {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ authorization_code: authorizationCode }),
      },
    );

    if (!response.ok) {
      throw new LiaAuthorizationExchangeError(
        response.status,
        await errorDetail(response),
      );
    }

    return parseContext(await response.json());
  };
};

export const createLiaApiKeyContextResolver = ({
  liaApiBaseUrl,
  fetchImpl = fetch,
  requestTimeoutMs = 10_000,
}: LiaApiKeyContextResolverOptions): LiaApiKeyContextResolver => {
  const baseUrl = liaApiBaseUrl.replace(/\/+$/, "");
  const timeoutMs =
    Number.isFinite(requestTimeoutMs) && requestTimeoutMs > 0
      ? requestTimeoutMs
      : 10_000;

  return async (
    apiKey: string,
    organizationPublicId: string,
    projectPublicId: string,
  ): Promise<TaskerAuthorizationContext> => {
    let response: Response;
    try {
      response = await fetchImpl(
        `${baseUrl}/api/o/${encodeURIComponent(organizationPublicId)}/projects/${encodeURIComponent(projectPublicId)}/tasker/api-key-context`,
        {
          method: "POST",
          headers: { authorization: `Bearer ${apiKey}` },
          signal: AbortSignal.timeout(timeoutMs),
        },
      );
    } catch (error) {
      if (
        error instanceof Error &&
        (error.name === "TimeoutError" || error.name === "AbortError")
      ) {
        throw new LiaAuthorizationExchangeError(
          503,
          "Lia authorization service timed out.",
        );
      }
      throw error;
    }

    if (!response.ok) {
      throw new LiaAuthorizationExchangeError(
        response.status,
        await errorDetail(response),
      );
    }

    return parseContext(await response.json());
  };
};
