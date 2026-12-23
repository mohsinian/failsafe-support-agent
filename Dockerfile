# One image, two services: the app, and the payment mock (different start command).
FROM python:3.11-slim

WORKDIR /srv
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

# Dependencies first, so a code change does not reinstall them.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY assignment/fde-data-pack ./assignment/fde-data-pack

RUN useradd --system appuser
USER appuser

EXPOSE 8000
# The database is set up first: if that fails, the app does not start. The host
# may set PORT. `exec` lets stop signals reach uvicorn directly.
CMD ["sh", "-c", "python -m app.setup_db && exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
