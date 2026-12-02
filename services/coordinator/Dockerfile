FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

WORKDIR /app

COPY requirements.txt pyproject.toml ./
RUN pip install --no-cache-dir --timeout 120 --retries 10 -r requirements.txt

COPY mx_projection.py ./
COPY contracts ./contracts
COPY coordinator_app ./coordinator_app

RUN mkdir -p /app/data

CMD ["python", "-m", "coordinator_app.main"]
