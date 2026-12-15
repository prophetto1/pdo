# Sets UV_PROJECT_ENVIRONMENT for services/api. No repo-local .venv.
$env:UV_PROJECT_ENVIRONMENT = Join-Path $env:LOCALAPPDATA "uv\envs\pdo-services-api"
