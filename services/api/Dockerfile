FROM node:22-bookworm-slim AS provider-build

WORKDIR /workspace

RUN corepack enable && corepack prepare pnpm@10.16.1 --activate

COPY package.json pnpm-lock.yaml pnpm-workspace.yaml ./
COPY packages/provider-catalog/package.json packages/provider-catalog/package.json
COPY packages/provider-runtime/package.json packages/provider-runtime/package.json
RUN pnpm install --frozen-lockfile \
    --filter @pdo/provider-catalog \
    --filter @pdo/provider-runtime

COPY third_party/models-dev/LICENSE third_party/models-dev/LICENSE
COPY third_party/models-dev/PROVENANCE.json third_party/models-dev/PROVENANCE.json
COPY third_party/opencode/LICENSE third_party/opencode/LICENSE
COPY third_party/opencode/PROVENANCE.md third_party/opencode/PROVENANCE.md
COPY scripts/check-provider-runtime-custody.mjs scripts/check-provider-runtime-custody.mjs
COPY packages/provider-catalog/src packages/provider-catalog/src
COPY packages/provider-catalog/test packages/provider-catalog/test
COPY packages/provider-catalog/generated packages/provider-catalog/generated
COPY packages/provider-catalog/tsconfig.json packages/provider-catalog/tsconfig.json
COPY packages/provider-runtime/src packages/provider-runtime/src
COPY packages/provider-runtime/test packages/provider-runtime/test
COPY packages/provider-runtime/scripts packages/provider-runtime/scripts
COPY packages/provider-runtime/SOURCE_MANIFEST.json packages/provider-runtime/SOURCE_MANIFEST.json
COPY packages/provider-runtime/tsconfig.json packages/provider-runtime/tsconfig.json

RUN pnpm --filter @pdo/provider-catalog run build && \
    pnpm --filter @pdo/provider-runtime run build && \
    node scripts/check-provider-runtime-custody.mjs

FROM python:3.11-slim-bookworm

WORKDIR /app/services/api

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/pdo-venv/bin:${PATH}" \
    PORT=8840 \
    PDO_HOST=0.0.0.0 \
    PDO_PROVIDER_NODE_EXECUTABLE=/usr/local/bin/node

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    libatomic1 \
    libpq5 \
    libstdc++6 \
    && rm -rf /var/lib/apt/lists/*

COPY --from=provider-build /usr/local/bin/node /usr/local/bin/node

COPY services/api/pyproject.toml services/api/uv.lock ./
RUN python -m pip install --no-cache-dir --no-deps uv==0.13.10 && \
    UV_PROJECT_ENVIRONMENT=/opt/pdo-venv uv sync --locked --compile-bytecode --no-dev --no-install-project \
        --no-cache --no-python-downloads --python /usr/local/bin/python

COPY services/api/alembic.ini /app/services/api/alembic.ini
COPY services/api/app /app/services/api/app
COPY services/api/pdo /app/services/api/pdo
COPY services/api/config.toml /app/services/api/config.toml
COPY services/api/migrations /app/services/api/migrations
COPY services/api/scripts/release-migrations.py /app/services/api/scripts/release-migrations.py
COPY services/api/session_templates /app/services/api/session_templates
COPY apps/web/src/config/visual.manifest.json /app/services/api/schemas/visual.manifest.json
COPY --from=provider-build /workspace/packages/provider-catalog/generated /app/packages/provider-catalog/generated
COPY --from=provider-build /workspace/packages/provider-runtime/dist /app/packages/provider-runtime/dist
COPY --from=provider-build /workspace/packages/provider-runtime/SOURCE_MANIFEST.json /app/packages/provider-runtime/SOURCE_MANIFEST.json
COPY --from=provider-build /workspace/third_party/models-dev/LICENSE /app/third_party/models-dev/LICENSE
COPY --from=provider-build /workspace/third_party/models-dev/PROVENANCE.json /app/third_party/models-dev/PROVENANCE.json
COPY --from=provider-build /workspace/third_party/opencode/LICENSE /app/third_party/opencode/LICENSE
COPY --from=provider-build /workspace/third_party/opencode/PROVENANCE.md /app/third_party/opencode/PROVENANCE.md

# Precompile PDO source after it reaches its final image paths.
RUN python -m compileall -q app pdo migrations

# Verify the running interpreter can load cached code without compiling source.
RUN python - <<'PY'
from importlib.machinery import SourceFileLoader
from importlib.util import find_spec
from pathlib import Path
from platform import python_version

class RequiredBytecodeLoader(SourceFileLoader):
    def source_to_code(self, data, path, *, _optimize=-1):
        raise RuntimeError(f"Missing or stale API image bytecode for {path}")

for source in (
    Path(find_spec("sqlalchemy").origin),
    Path("app/database.py"),
    Path("migrations/env.py"),
    max(Path("migrations/versions").glob("[0-9]*.py")),
):
    RequiredBytecodeLoader(source.stem, str(source)).get_code(source.stem)
    print(f"Python {python_version()} loaded bytecode for {source}")

# Exercise database instrumentation without opening a connection.
from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

from app.database import configure_sqlalchemy_instrumentation

configure_sqlalchemy_instrumentation()
if not SQLAlchemyInstrumentor().is_instrumented_by_opentelemetry:
    raise RuntimeError("PDO SQLAlchemy instrumentation did not start")
PY

EXPOSE 8840 7110

CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.asgi:app --host 0.0.0.0 --port ${PORT:-8840}"]
