FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY pyproject.toml README.md LICENSE ./
COPY src ./src

RUN pip install --no-cache-dir . && \
    useradd --create-home --shell /usr/sbin/nologin teledram

USER teledram

ENTRYPOINT ["python", "-m", "teledram.main"]
