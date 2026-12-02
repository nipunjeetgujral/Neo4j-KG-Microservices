FROM python:3.11-slim

WORKDIR /app
RUN pip install --no-cache-dir fastapi>=0.110.0 uvicorn>=0.29.0 pydantic>=2.6.0
COPY services/mock_ollama/app.py /app/app.py

CMD ["sh", "-c", "uvicorn app:app --host 0.0.0.0 --port ${MOCK_PORT:-11440}"]
