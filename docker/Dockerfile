FROM python:3.12-slim
WORKDIR /srv
RUN pip install --no-cache-dir uv==0.12.3
COPY pyproject.toml uv.lock ./
COPY app ./app
RUN uv sync --frozen --no-dev
COPY alembic.ini ./
COPY migrations ./migrations
RUN useradd --uid 10001 --create-home radar
USER radar
CMD [".venv/bin/uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
