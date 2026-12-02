FROM python:3.11-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY kg_core /app/kg_core
COPY services /app/services
COPY ontology.yaml /app/ontology.yaml

CMD ["sh", "-c", "python -c 'from kg_core.config import load_config; import os; p=str(load_config().services[\"ingestion\"].port); os.execvp(\"uvicorn\", [\"uvicorn\", \"services.ingestion_service.app:create_ingestion_app\", \"--factory\", \"--host\", \"0.0.0.0\", \"--port\", p])'"]
