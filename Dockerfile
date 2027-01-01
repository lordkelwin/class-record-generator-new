# ======================================================================
# Cloud Run / Firebase Backend Dockerfile for USeP OBE Studio Pilot
# ======================================================================
FROM python:3.11-slim

# Prevent Python from writing bytecode files, enable unbuffered logs, set Cloud Run port & PaddleOCR runtime env
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080 \
    TZ=Asia/Manila \
    DATA_DIR=/app/data \
    USE_FIREBASE=true \
    FLASK_ENV=production \
    HOME=/app \
    PADDLEOCR_MODEL_DIR=/app/models/paddleocr \
    PADDLE_HOME=/app/models/paddleocr \
    OMP_NUM_THREADS=2 \
    FLAGS_use_mkldnn=0

WORKDIR /app

# Install system timezone data, fonts, PaddleOCR shared libs, Tesseract OCR fallback, Poppler for PDF OCR, and curl
RUN apt-get update && apt-get install -y --no-install-recommends \
    tzdata \
    fonts-liberation \
    fonts-dejavu-core \
    tesseract-ocr \
    poppler-utils \
    libgomp1 \
    libgl1 \
    libglib2.0-0 \
    libsm6 \
    libxext6 \
    libxrender1 \
    curl \
    && ln -snf /usr/share/zoneinfo/Asia/Manila /etc/localtime \
    && echo "Asia/Manila" > /etc/timezone \
    && rm -rf /var/lib/apt/lists/*

# Install Python dependencies cleanly from requirements.txt
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Pre-bake PaddleOCR det/rec/cls model weights before copying app source so layer caching survives code deploys
COPY paddle_ocr_engine.py ./
RUN mkdir -p /app/models/paddleocr && python paddle_ocr_engine.py --download-models /app/models/paddleocr

# Copy application source, templates, bundled controlled-form fonts (Cinzel-Bold.otf), and curriculum bundles
COPY . .
RUN test -f "/app/samples/class record.xlsx" || test -f "/app/Samples/class record.xlsx"
RUN test -f "/app/samples/FM-USeP-MID-10 Course Learning Outcome Evaluation Result.xlsx" || test -f "/app/Samples/FM-USeP-MID-10 Course Learning Outcome Evaluation Result.xlsx"

# Ensure writable runtime directories exist
RUN mkdir -p /app/data /app/static/signatures /app/exports

# Expose Cloud Run / local HTTP port
EXPOSE 8080

# Lightweight health check verifying Flask + Gunicorn readiness
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD curl -f http://127.0.0.1:${PORT}/api/health || exit 1

# Launch production multi-threaded Gunicorn WSGI server
CMD ["gunicorn", "--config", "gunicorn_config.py", "app:app"]
