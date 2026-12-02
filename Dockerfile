FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir .
COPY evals ./evals

ENV FIELD_OPS_DB=/app/data/cmms.db FIELD_OPS_TRACES=/app/traces
EXPOSE 8000
HEALTHCHECK CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')"
CMD ["uvicorn", "field_ops_agent.api:app", "--host", "0.0.0.0", "--port", "8000"]
