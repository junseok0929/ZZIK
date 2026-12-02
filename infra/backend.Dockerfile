FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app/backend
WORKDIR /app
COPY backend/requirements.lock /app/backend/requirements.lock
RUN pip install --no-cache-dir -r backend/requirements.lock
COPY infra/fetch_face_models.py /tmp/fetch_face_models.py
RUN python /tmp/fetch_face_models.py /app/models && rm /tmp/fetch_face_models.py
COPY backend /app/backend
COPY frontend/public/demo /app/frontend/public/demo
RUN mkdir -p /app/data/storage && useradd -u 10001 -M app && chown -R app:app /app/data
USER app
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
