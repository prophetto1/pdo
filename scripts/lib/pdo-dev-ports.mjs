export const PDO_PORTS = Object.freeze({
  web: 8800,
  api: 8840,
  mcpHttp: 8841,
  mcpSse: 8842,
  otelGrpc: 8837,
  otelHttp: 8838,
  jaegerUi: 8886,
  localRuntimeGrpc: 7110,
});

export const FORBIDDEN_LEGACY_PORTS = Object.freeze([8300, 8301, 8302]);

export const PORT_REGISTRY = Object.freeze([
  { port: PDO_PORTS.web, service: 'PDO web Vite', owner: 'apps/web' },
  { port: PDO_PORTS.api, service: 'PDO API/WebSocket', owner: 'services/api' },
  { port: PDO_PORTS.mcpHttp, service: 'PDO MCP streamable HTTP', owner: 'services/api' },
  { port: PDO_PORTS.mcpSse, service: 'PDO MCP SSE', owner: 'services/api' },
  { port: PDO_PORTS.otelGrpc, service: 'PDO OTel Collector gRPC', owner: 'ops/otel' },
  { port: PDO_PORTS.otelHttp, service: 'PDO OTel Collector HTTP', owner: 'ops/otel' },
  { port: PDO_PORTS.jaegerUi, service: 'PDO Jaeger UI', owner: 'ops/otel' },
  {
    port: PDO_PORTS.localRuntimeGrpc,
    service: 'PDO local runtime gRPC gateway',
    owner: 'services/api/app/local_runtime_gateway',
  },
]);

export function localWebUrl(path = '') {
  return localUrl(PDO_PORTS.web, path);
}

export function localApiUrl(path = '') {
  return localUrl(PDO_PORTS.api, path);
}

export function localMcpHttpUrl(path = '/mcp') {
  return localUrl(PDO_PORTS.mcpHttp, path);
}

export function localMcpSseUrl(path = '/sse') {
  return localUrl(PDO_PORTS.mcpSse, path);
}

export function localOtelHttpTracesUrl() {
  return localUrl(PDO_PORTS.otelHttp, '/v1/traces');
}

export function localJaegerUrl() {
  return localUrl(PDO_PORTS.jaegerUi);
}

export function localRuntimeGrpcTarget() {
  return `127.0.0.1:${PDO_PORTS.localRuntimeGrpc}`;
}

function localUrl(port, path) {
  const normalizedPath = path ? (path.startsWith('/') ? path : `/${path}`) : '';
  return `http://127.0.0.1:${port}${normalizedPath}`;
}
