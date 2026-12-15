export type TaskerRequestScope = {
  organizationPublicId: string | null;
  projectPublicId: string;
};

export type TaskerTransport = (
  input: RequestInfo | URL,
  init?: RequestInit,
) => Promise<Response>;

export type TaskerCookieSession = <T>(
  operation: () => Promise<T>,
) => Promise<T>;

export type TaskerClientConfiguration = {
  baseUrl?: string | null;
  scope?: TaskerRequestScope;
  transport?: TaskerTransport;
  invalidateCookieSession?: () => void;
  withCookieSession?: TaskerCookieSession;
};

export type TaskerRequestClient = Readonly<{
  getApiUrl: (path: string) => string;
  invalidateSocketSession: () => void;
  scope: Readonly<TaskerRequestScope>;
  scopedFetch: (path: string, init?: RequestInit) => Promise<Response>;
  withSocketSession: <T>(operation: () => Promise<T>) => Promise<T>;
}>;

type TaskerClientRequestArgs = {
  param?: Record<string, string | number>;
  query?: Record<string, unknown>;
  json?: unknown;
  form?: BodyInit;
  header?: HeadersInit;
};

type TaskerCapturedRequest = (
  method: string,
  segments: string[],
  args?: TaskerClientRequestArgs,
) => Promise<Response>;

const capturedRequestByClient = new WeakMap<
  TaskerRequestClient,
  TaskerCapturedRequest
>();
const boundTaskerClientStack: TaskerRequestClient[] = [];

const env = (
  import.meta as ImportMeta & {
    env?: Record<string, string | undefined>;
  }
).env;

let configuredBaseUrl = env?.VITE_LIA_TASKER_API_URL ?? null;
let configuredScope: TaskerRequestScope = {
  organizationPublicId: null,
  projectPublicId: "",
};
let configuredTransport: TaskerTransport = (input, init) => fetch(input, init);
let configuredCookieSession: TaskerCookieSession = (operation) => operation();
let configuredCookieSessionInvalidation: () => void = () => undefined;

export const windowId = Math.random().toString(36).substring(2, 11);

export function resolveApiBaseUrl(value: string | null | undefined) {
  if (!value) return null;
  const base = value.replace(/\/+$/, "");
  return base.endsWith("/api") ? base : `${base}/api`;
}

export function getApiUrl(path: string) {
  const baseUrl = resolveApiBaseUrl(configuredBaseUrl);
  if (!baseUrl) {
    throw new Error(
      "Lia Tasker service is unavailable: VITE_LIA_TASKER_API_URL is not configured.",
    );
  }
  const normalizedPath = `/${path.replace(/^\/+/, "")}`;
  return new URL(`${baseUrl}${normalizedPath}`, window.location.origin).toString();
}

export function createTaskerClient({
  baseUrl = env?.VITE_LIA_TASKER_API_URL ?? null,
  scope = { organizationPublicId: null, projectPublicId: "" },
  transport = (input, init) => fetch(input, init),
  invalidateCookieSession = () => undefined,
  withCookieSession = (operation) => operation(),
}: TaskerClientConfiguration): TaskerRequestClient {
  const capturedScope = Object.freeze({ ...scope });
  const capturedBaseUrl = baseUrl;

  const capturedGetApiUrl = (path: string) => {
    const resolvedBaseUrl = resolveApiBaseUrl(capturedBaseUrl);
    if (!resolvedBaseUrl) {
      throw new Error(
        "Lia Tasker service is unavailable: VITE_LIA_TASKER_API_URL is not configured.",
      );
    }
    const normalizedPath = `/${path.replace(/^\/+/, "")}`;
    return new URL(
      `${resolvedBaseUrl}${normalizedPath}`,
      window.location.origin,
    ).toString();
  };

  const scopedFetch = async (
    path: string,
    init: RequestInit = {},
  ): Promise<Response> => {
    const headers = new Headers(init.headers);
    headers.set("X-Kaneo-Window-Id", windowId);
    if (capturedScope.organizationPublicId) {
      headers.set(
        "X-Lia-Organization-Public-Id",
        capturedScope.organizationPublicId,
      );
    }
    if (capturedScope.projectPublicId) {
      headers.set("X-Lia-Project-Public-Id", capturedScope.projectPublicId);
    }
    if (init.body && !headers.has("Content-Type")) {
      headers.set("Content-Type", "application/json");
    }
    return transport(capturedGetApiUrl(path), {
      cache: "no-store",
      credentials: "include",
      ...init,
      headers,
    });
  };

  const capturedRequest: TaskerCapturedRequest = async (
    method,
    segments,
    args = {},
  ) => {
    const routeSegments = segments[0] === "api" ? segments.slice(1) : segments;
    const path = routeSegments
      .map((segment) => {
        if (!segment.startsWith(":")) return segment;
        const key = segment.slice(1);
        const value = args.param?.[key];
        if (value == null) {
          throw new Error(`Missing Tasker route parameter: ${key}`);
        }
        return encodeURIComponent(String(value));
      })
      .join("/");
    const url = new URL(capturedGetApiUrl(path));
    appendQuery(url, args.query);

    const headers = new Headers(args.header);
    headers.set("X-Kaneo-Window-Id", windowId);
    if (capturedScope.organizationPublicId) {
      headers.set(
        "X-Lia-Organization-Public-Id",
        capturedScope.organizationPublicId,
      );
    }
    if (capturedScope.projectPublicId) {
      headers.set("X-Lia-Project-Public-Id", capturedScope.projectPublicId);
    }

    let body: BodyInit | undefined;
    if (args.json !== undefined) {
      headers.set("Content-Type", "application/json");
      body = JSON.stringify(args.json);
    } else if (args.form !== undefined) {
      body = args.form;
    }

    return transport(url, {
      body,
      cache: "no-store",
      credentials: "include",
      headers,
      method,
    });
  };

  const requestClient: TaskerRequestClient = Object.freeze({
    getApiUrl: capturedGetApiUrl,
    invalidateSocketSession: invalidateCookieSession,
    scope: capturedScope,
    scopedFetch,
    withSocketSession: withCookieSession,
  });
  capturedRequestByClient.set(requestClient, capturedRequest);
  return requestClient;
}

export function configureTaskerClient({
  baseUrl,
  scope,
  transport,
  invalidateCookieSession,
  withCookieSession,
}: TaskerClientConfiguration) {
  if (baseUrl !== undefined) configuredBaseUrl = baseUrl;
  if (scope) configuredScope = scope;
  configuredTransport = transport ?? ((input, init) => fetch(input, init));
  configuredCookieSession = withCookieSession ?? ((operation) => operation());
  configuredCookieSessionInvalidation =
    invalidateCookieSession ?? (() => undefined);
  return getConfiguredTaskerClient();
}

export function getConfiguredTaskerClient(): TaskerRequestClient {
  return createTaskerClient({
    baseUrl: configuredBaseUrl,
    scope: configuredScope,
    transport: configuredTransport,
    invalidateCookieSession: configuredCookieSessionInvalidation,
    withCookieSession: configuredCookieSession,
  });
}

/**
 * Host seam for the donor project WebSocket. Lia holds its shared Tasker
 * cookie lock until the opening handshake has succeeded or failed.
 */
export function withTaskerSocketSession<T>(
  operation: () => Promise<T>,
): Promise<T> {
  return configuredCookieSession(operation);
}

/** Force the next locked socket handshake to mint/exchange fresh authority. */
export function invalidateTaskerSocketSession(): void {
  configuredCookieSessionInvalidation();
}

/**
 * Fetch against the configured tasker service with the Lia scope headers and
 * transport already applied. `path` is relative to the `/api` base
 * (e.g. "note", "note/123"). Lets Lia-owned surface views (Notes) reuse the
 * surface's session without re-plumbing configuration.
 */
export async function taskerScopedFetch(
  path: string,
  init: RequestInit = {},
  scope: TaskerRequestScope = configuredScope,
): Promise<Response> {
  const url = getApiUrl(path);
  const headers = new Headers(init.headers);
  headers.set("X-Kaneo-Window-Id", windowId);
  if (scope.organizationPublicId) {
    headers.set(
      "X-Lia-Organization-Public-Id",
      scope.organizationPublicId,
    );
  }
  if (scope.projectPublicId) {
    headers.set("X-Lia-Project-Public-Id", scope.projectPublicId);
  }
  if (init.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  return configuredTransport(url, {
    cache: "no-store",
    credentials: "include",
    ...init,
    headers,
  });
}

export function taskerClientFetch(
  client: TaskerRequestClient | undefined,
  path: string,
  init: RequestInit,
  scope: TaskerRequestScope,
): Promise<Response> {
  if (!client) return taskerScopedFetch(path, init, scope);
  if (
    client.scope.organizationPublicId !== scope.organizationPublicId ||
    client.scope.projectPublicId !== scope.projectPublicId
  ) {
    throw new Error(
      "Captured Tasker client does not match the mounted Tasker scope.",
    );
  }
  return client.scopedFetch(path, init);
}

function appendQuery(
  url: URL,
  query: Record<string, unknown> | undefined,
) {
  if (!query) return;
  for (const [key, rawValue] of Object.entries(query)) {
    if (rawValue == null) continue;
    const values = Array.isArray(rawValue) ? rawValue : [rawValue];
    for (const value of values) {
      url.searchParams.append(key, String(value));
    }
  }
}

export function withTaskerClient<T>(
  requestClient: TaskerRequestClient,
  operation: () => T,
): T {
  if (!capturedRequestByClient.has(requestClient)) {
    throw new Error("Tasker request client was not created by createTaskerClient.");
  }
  boundTaskerClientStack.push(requestClient);
  try {
    return operation();
  } finally {
    const released = boundTaskerClientStack.pop();
    if (released !== requestClient) {
      boundTaskerClientStack.length = 0;
      throw new Error("Tasker captured client operation stack is corrupted.");
    }
  }
}

async function request(
  method: string,
  segments: string[],
  args: TaskerClientRequestArgs = {},
) {
  const requestClient = boundTaskerClientStack.at(-1);
  if (!requestClient) {
    throw new Error(
      "Tasker request client is unavailable outside a captured client operation.",
    );
  }
  const capturedRequest = capturedRequestByClient.get(requestClient);
  if (!capturedRequest) {
    throw new Error("Captured Tasker request client is not registered.");
  }
  return capturedRequest(method, segments, args);
}

function createClientNode(segments: string[]): unknown {
  return new Proxy(() => undefined, {
    get(_target, property) {
      if (property === "then") return undefined;
      if (typeof property !== "string") return undefined;
      if (property.startsWith("$")) {
        const method = property.slice(1).toUpperCase();
        return (args?: Parameters<typeof request>[2]) =>
          request(method, segments, args);
      }
      return createClientNode([...segments, property]);
    },
  });
}

export const client = createClientNode([]) as any;
