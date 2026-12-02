FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY backend ./backend
COPY frontend ./frontend
COPY entrypoint.py ./entrypoint.py

RUN useradd -m -u 1000 adaptrun && mkdir -p /app/data && chown -R adaptrun:adaptrun /app

EXPOSE 8000
HEALTHCHECK --interval=60s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/manifest.json', timeout=4)" || exit 1

# Fixes bind-mounted ./data ownership from legacy root installs, then drops privileges to non-root `adaptrun` (UID 1000)
ENTRYPOINT ["python", "/app/entrypoint.py"]
# Single worker: one background scheduler thread and safe SQLite access
CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
