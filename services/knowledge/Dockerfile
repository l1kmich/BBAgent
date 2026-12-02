FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app/src
WORKDIR /app
COPY requirements.txt pyproject.toml ./
RUN pip install --no-cache-dir --timeout 120 --retries 10 -r requirements.txt
COPY alembic.ini ./
COPY alembic ./alembic
COPY src ./src
COPY data ./data
EXPOSE 8080
CMD ["sh", "-ec", "python -m knowledge.wait_for_db; alembic upgrade head; python -m knowledge.seed_data; if [ -n \"$OPENROUTER_API_KEY\" ] && [ \"${SEARCH_MODE:-lexical}\" != lexical ]; then python -m knowledge.backfill_embeddings || printf '%s\\n' embeddings_unavailable; fi; exec uvicorn knowledge.app:app --host 0.0.0.0 --port 8080"]
