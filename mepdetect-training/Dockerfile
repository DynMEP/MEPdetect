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

# Copy requirements first for better caching
COPY requirements.txt requirements-cu128.txt ./

# Fetch only the CUDA wheels from PyTorch. Resolve all their dependencies
# with the application pins on PyPI, including the NVIDIA runtime packages.
RUN if [ "$TORCH_PROFILE" = "cu128" ]; then \
        pip install --no-cache-dir --no-deps --index-url https://download.pytorch.org/whl/cu128 -r requirements-cu128.txt && \
        grep -Ev '^torch(vision)?==' requirements.txt > /tmp/common.txt && \
        pip install --no-cache-dir -r requirements-cu128.txt -r /tmp/common.txt; \
    else pip install --no-cache-dir -r requirements.txt; fi && pip check

# Copy application code
COPY train_main.py .
COPY training_engine.py .
COPY dataset_manager.py .
COPY model_registry.py dataset_integrity.py job_queue.py training_deployment.py ./
COPY autolearn/ ./autolearn/

# Create necessary directories
RUN mkdir -p /app/datasets /app/models /app/training

# Operate on local inputs only. Generic initialization uses the bundled YAML.
ENV YOLO_OFFLINE=true YOLO_AUTOINSTALL=false

# Expose port
EXPOSE 8000

# Health check
HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=5)"

# Run application
CMD ["uvicorn", "train_main:app", "--host", "0.0.0.0", "--port", "8000"]
