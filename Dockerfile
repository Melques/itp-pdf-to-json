FROM python:3.12-slim AS base
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr libgomp1 libglib2.0-0 libgl1 && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir --no-compile numpy opencv-python-headless pillow psutil pypdfium2 requests openpyxl
COPY *.py ./
COPY inventory.schema.json ./
ENV PADDLE_PDX_CACHE_HOME=/app/.cache/paddlex PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK=True
ENTRYPOINT ["python","itp.py"]
FROM base AS neural
RUN pip install --no-cache-dir torch torchvision --index-url https://download.pytorch.org/whl/cpu && pip install --no-cache-dir -r requirements.txt
