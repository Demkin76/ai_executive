FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/app/backend
WORKDIR /app
COPY backend/requirements.lock /app/backend/requirements.lock
COPY backend/requirements-stt.txt /app/backend/requirements-stt.txt
ARG INSTALL_LOCAL_STT=false
RUN pip install --no-cache-dir -r backend/requirements.lock && useradd --uid 10001 --create-home executive
RUN if [ "$INSTALL_LOCAL_STT" = "true" ]; then pip install --no-cache-dir -r backend/requirements-stt.txt; fi
COPY backend /app/backend
COPY scripts /app/scripts
RUN mkdir -p /app/data/private && chown -R executive:executive /app/data
USER executive
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
