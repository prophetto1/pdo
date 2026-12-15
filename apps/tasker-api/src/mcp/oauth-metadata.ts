/**
 * OAuth discovery documents for hosted Tasker MCP (Lia-native).
 *
 * Identity stays on Lia: clients obtain `liak_` user API keys from the control
 * plane (User Settings). Tasker validates those keys (or agent `liats_` sessions)
 * and serves MCP over Streamable HTTP. This is not Kaneo Better Auth.
 */

export type OAuthMetadataOptions = {
  /** Absolute public base of this Tasker API (no trailing slash). */
  publicBaseUrl: string;
};

export function oauthAuthorizationServerMetadata({
  publicBaseUrl,
}: OAuthMetadataOptions) {
  const base = publicBaseUrl.replace(/\/+$/, "");
  return {
    issuer: base,
    authorization_endpoint: `${base}/api/mcp/authorize`,
    token_endpoint: `${base}/api/mcp/token`,
    registration_endpoint: `${base}/api/mcp/register`,
    response_types_supported: ["code"],
    grant_types_supported: [
      "client_credentials",
      "urn:ietf:params:oauth:grant-type:token-exchange",
    ],
    code_challenge_methods_supported: ["S256"],
    token_endpoint_auth_methods_supported: ["none", "client_secret_post"],
    scopes_supported: ["tasker:read"],
    service_documentation:
      "https://github.com/prophetto1/lia — Tasker MCP uses Lia user API keys (liak_) or agent sessions (liats_).",
  };
}

export function oauthProtectedResourceMetadata({
  publicBaseUrl,
}: OAuthMetadataOptions) {
  const base = publicBaseUrl.replace(/\/+$/, "");
  return {
    resource: `${base}/mcp`,
    authorization_servers: [base],
    bearer_methods_supported: ["header"],
    scopes_supported: ["tasker:read"],
    resource_documentation:
      "Lia Tasker hosted MCP. Present Authorization: Bearer <liak_…|liats_…> plus X-Lia-Organization-Public-Id and X-Lia-Project-Public-Id for API keys.",
  };
}
