import os from 'node:os';
import path from 'node:path';

export const PDO_API_UV_ENV_NAME = 'pdo-services-api';

/** uv project environment path for services/api (no repo-local .venv). */
export function pdoApiUvEnvironmentPath() {
  if (process.platform === 'win32' && process.env.LOCALAPPDATA) {
    return path.join(process.env.LOCALAPPDATA, 'uv', 'envs', PDO_API_UV_ENV_NAME);
  }

  return path.join(os.homedir(), '.local', 'share', 'uv', 'envs', PDO_API_UV_ENV_NAME);
}
