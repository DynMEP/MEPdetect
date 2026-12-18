FROM python:3.10-slim

# Set working directory
WORKDIR /app

# Share the CPU base across the two services. Resolve dependencies with
# the pinned application requirements after selecting the PyTorch wheels.
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgl1 libglib2.0-0 libsm6 libxext6 libxrender1 libgomp1 \
    tesseract-ocr tesseract-ocr-spa wget \
    && rm -rf /var/lib/apt/lists/*

ARG TORCH_PROFILE=pinned
RUN if [ "$TORCH_PROFILE" = pinned ]; then \
        pip install --no-cache-dir --no-deps --index-url https://download.pytorch.org/whl/cpu \
            torch==2.2.0+cpu torchvision==0.17.0+cpu; \
    fi

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && pip check

# Copy application code
COPY main.py .
COPY detection_engine.py .
COPY file_processor.py .
COPY result_exporter.py .
COPY circuit_tracer.py .
COPY pdf_geometry.py .
COPY segment_graph.py .
COPY calibration.py .
COPY plan_tokens.py .
COPY reconcile.py .

# ⭐ NEW: Copy database models for logging support
COPY db_models.py .
COPY auth.py .

# Diagnostics: tracing a sheet from the command line needs the same
# dependencies as the API, so the tool ships with it.
COPY tools/ ./tools/

# Create necessary directories
RUN mkdir -p /app/uploads /app/results /app/models

# Keep the public fallback outside the host-mounted registry.
RUN mkdir -p /opt/mepdetect && \
    wget -q https://github.com/ultralytics/assets/releases/download/v8.3.0/yolo11s.pt -O /opt/mepdetect/yolo11s.pt && \
    echo "85a76fe86dd8afe384648546b56a7a78580c7cb7b404fc595f97969322d502d5  /opt/mepdetect/yolo11s.pt" | sha256sum -c -
ENV YOLO_OFFLINE=true YOLO_AUTOINSTALL=false

# Expose port
EXPOSE 8000

# Health check
HEALTHCHECK --interval=30s --timeout=10s --start-period=40s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=5)"

# Run application
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]