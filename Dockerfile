FROM python:3.12-slim

WORKDIR /app

RUN useradd --create-home --shell /bin/bash appuser

COPY requirements.txt pyproject.toml ./
RUN pip install --no-cache-dir -r requirements.txt

COPY src ./src
COPY tests ./tests
RUN pip install --no-cache-dir --no-deps -e .

RUN mkdir -p /app/data && chown -R appuser:appuser /app
USER appuser

ENV JOB_RADAR_DB_PATH=/app/data/job_radar.db
ENV PYTHONUNBUFFERED=1

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"

CMD ["uvicorn", "job_radar.api:app", "--host", "0.0.0.0", "--port", "8000"]
