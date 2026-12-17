# Export Document Automation POC: Streamlit + SQLite, LibreOffice for DOCX -> PDF.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    DATABASE_URL=sqlite:////data/app.db STORAGE_DIR=/data/files \
    LLM_ENABLED=0

# libreoffice-writer converts the Word templates to PDF; fonts keep the layout stable.
RUN apt-get update \
 && apt-get install -y --no-install-recommends libreoffice-writer fonts-liberation fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py ui_common.py alembic.ini ./
COPY .streamlit ./.streamlit
COPY config ./config
COPY db ./db
COPY pages ./pages
COPY services ./services
COPY templates ./templates

# SQLite file and generated documents live on the persistent disk mounted at /data.
# Runs as root on purpose: Render and Fly mount the persistent disk owned by root.
RUN mkdir -p /data
VOLUME /data
EXPOSE 8501

# Render sets $PORT; Fly.io uses 8501 (fly.toml internal_port).
CMD ["sh", "-c", "streamlit run app.py --server.port=${PORT:-8501} --server.address=0.0.0.0 --server.headless=true"]
