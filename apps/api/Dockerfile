FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir uv

# Dependencies in their own layer, so a source-only change doesn't reinstall
# them. uv.lock is copied by name, never a glob: a glob silently tolerates its
# absence and quietly resolves dependencies fresh on every build.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

COPY . .
RUN uv sync --locked --no-dev

# Call the built virtualenv directly instead of `uv run`: `uv run` re-syncs
# the environment on every invocation using the default groups (which include
# dev), silently undoing the build-time --no-dev and pulling ruff/black back
# in — plus requiring network access — on every container start.
# `sh -c` because Railway injects $PORT and exec form performs no variable
# expansion; `exec` keeps uvicorn as PID 1 so it still receives SIGTERM. The
# :-8000 default keeps `docker run` and local use unchanged.
CMD ["sh", "-c", "exec /app/.venv/bin/uvicorn lewis_api.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
