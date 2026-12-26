FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8000

WORKDIR /app

# Install minimal OS dependencies for PDF parsing, DOCX/lxml, and OCR fallback
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    build-essential \
    libxml2-dev \
    libxslt1-dev \
    tesseract-ocr \
    libpq5 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

ARG APP_GIT_SHA=dev
ARG BUILD_TIMESTAMP=unknown
ENV APP_GIT_SHA=${APP_GIT_SHA} \
    BUILD_TIMESTAMP=${BUILD_TIMESTAMP}

EXPOSE 8000

# Default command starts FastAPI via Uvicorn; overridden in compose for worker
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]
