FROM python:3.14-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    FASTEMBED_CACHE_PATH=/home/appuser/fastembed

RUN useradd --create-home appuser && install -d -o appuser -g appuser /app
WORKDIR /app

COPY requirements.txt constraints.txt ./
RUN pip install --no-cache-dir -r requirements.txt -c constraints.txt

# Everything from here on is written as appuser, so no layer is duplicated by a chown.
USER appuser

# Bake the embedding model into the image so a cold start does not download it.
# Only embeddings.py is copied first, so other code changes keep this layer cached.
COPY --chown=appuser app/__init__.py app/
COPY --chown=appuser app/data/__init__.py app/data/embeddings.py app/data/
RUN python -c "from app.data.embeddings import Embedder; Embedder().embed_query('warm up')"

COPY --chown=appuser . .

EXPOSE 8501
CMD ["python", "-m", "streamlit", "run", "streamlit_app.py", \
     "--server.port=8501", "--server.address=0.0.0.0", \
     "--server.headless=true", "--server.runOnSave=false"]
