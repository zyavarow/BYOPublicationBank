# Publication Bank web app (Linux). Build:  docker build -t publication-bank .
# Everything an installation keeps (organization settings, uploaded files) lives in /data: mount a volume there.
FROM python:3.14-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HF_HOME=/models \
    PUBBANK_HOME=/data \
    MALLOC_ARENA_MAX=2 \
    OPENBLAS_NUM_THREADS=2 \
    DOCLING_ARTIFACTS_PATH=/models/docling

WORKDIR /app

# libraries the PDF reader's image code (OpenCV) needs on a slim Linux
RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 && rm -rf /var/lib/apt/lists/*

COPY requirements-web.txt .
RUN pip install -r requirements-web.txt

# The PDF reader (Docling), so organizations can upload PDFs on the website. CPU-only torch first: the default one
# brings ~3 GB of graphics-card libraries a web server cannot use.
RUN pip install torch==2.14.1 torchvision==0.29.1 --index-url https://download.pytorch.org/whl/cpu
COPY requirements-pdf.txt .
RUN pip install -r requirements-pdf.txt

# the search model and the PDF reader's models are part of the image, so the app never downloads anything when it runs
COPY scripts/fetch_model.py scripts/fetch_model.py
RUN python scripts/fetch_model.py
COPY scripts/fetch_pdf_models.py scripts/fetch_pdf_models.py
RUN python scripts/fetch_pdf_models.py download

COPY . .
# read a tiny test PDF with downloads switched off: if the reader cannot work, the build stops here
RUN python scripts/fetch_pdf_models.py check
RUN mkdir -p /data

# (No VOLUME line: Railway does not allow it. On Railway, attach a volume at /data in its dashboard; docker compose mounts one itself.)
EXPOSE 8000

# One worker only: background jobs are kept in this process's memory. The host sets PORT.
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1 --proxy-headers --forwarded-allow-ips='*'"]
