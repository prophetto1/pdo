# PDO Local Runtime

`pdo-local-runtime` is the installable, user-scoped Windows client for PDO's
typed local-runtime gRPC protocol. It stores non-secret binding state in a
user-local SQLite database and binding credentials in Windows Credential
Manager through `keyring`.

The foundation exposes only health, capability reporting, bounded diagnostic
echo, and lifecycle events. It has no command execution, shell, terminal, file,
repository, upload, or arbitrary-send capability.

The default Windows home is `%LOCALAPPDATA%\PDO\local-runtime`. Development
uses the external uv environment configured by
`scripts/dev/local-runtime-uv-env.ps1`; no repository-local virtual environment
is created.

## Gateway transport and release status

The private local runtime gateway listens on loopback port 7110. A hosted
gateway requires TLS and HTTP/2 on port 443. The hosted gateway is package-ready
and pending deployment.
