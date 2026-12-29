# syntax=docker/dockerfile:1
# The whole system in one image: website, PostgreSQL, text recognition, Ollama and the language model.
# Built by tools/build_image.py, which passes the model files on this computer as the contexts "gemma" and "ocr".

ARG OLLAMA_IMAGE=ollama/ollama:latest

# --- Python packages, without the parts that are never used here ---
FROM python:3.12-slim AS packages
COPY requirements.txt web.txt
COPY ai_service/requirements.txt ai.txt
RUN pip install --no-cache-dir --no-compile --root-user-action=ignore --prefix=/install -r web.txt -r ai.txt
RUN set -e; cd /install/lib/python3.12/site-packages; \
    # The same OpenCV without its windows and Qt. PaddleX looks for the package name, so that record stays.
    version=$(ls -d opencv_contrib_python-*.dist-info | sed -E 's/.*-(.*)\.dist-info/\1/'); \
    rm -rf cv2 opencv_contrib_python.libs; \
    pip install --no-cache-dir --no-compile --no-deps --root-user-action=ignore --target=/headless "opencv-contrib-python-headless==$version"; \
    cp -a /headless/cv2 /headless/*.libs .; \
    rm -rf cv2/data paddle/include; \
    find . -type d \( -name tests -o -name __pycache__ \) -prune -exec rm -rf {} +

# --- PostgreSQL 17 without its compiler (LLVM), which needs more space than the database itself ---
FROM python:3.12-slim AS postgres
RUN set -e; apt-get update; cd /tmp; \
    apt-get download postgresql-17 postgresql-client-17 postgresql-17-pgvector; \
    mkdir /pg; for file in *.deb; do dpkg -x "$file" /pg; done; \
    rm -rf /pg/usr/lib/postgresql/17/lib/bitcode /pg/usr/lib/postgresql/17/lib/llvmjit*; \
    mkdir -p /out/usr/lib /out/usr/share; mv /pg/usr/lib/postgresql /out/usr/lib/; mv /pg/usr/share/postgresql /out/usr/share/

# --- Ollama with one graphics library: CUDA 13 covers current NVIDIA cards, everything else uses the processor ---
FROM ${OLLAMA_IMAGE} AS ollama
RUN mkdir -p /out/usr/bin /out/usr/lib/ollama && cp /usr/bin/ollama /out/usr/bin/ \
    && cd /usr/lib/ollama && cp -a *.so* llama-server *LICENSE* cuda_v13 /out/usr/lib/ollama/

# --- The image itself ---
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    PATH=/usr/lib/postgresql/17/bin:$PATH \
    OLLAMA_HOST=127.0.0.1:11434 OLLAMA_MODELS=/models OLLAMA_NOPRUNE=1 OLLAMA_CONTEXT_LENGTH=4096 OLLAMA_KEEP_ALIVE=30m \
    CUDA_CACHE_PATH=/data/cuda \
    OLLAMA_MODEL=gemma4:e2b AI_SERVICE_URL=http://127.0.0.1:8002 SECRET_KEY_FILE=/data/private/secret_key
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 libglib2.0-0t64 \
        libpq5 libicu76 libxml2 libxslt1.1 libldap2 libgssapi-krb5-2 libpam0g liblz4-1 libzstd1 libnuma1 \
    && rm -rf /var/lib/apt/lists/* /usr/share/doc/* /usr/share/man/* \
    && useradd --create-home app && mkdir -p /app /data && ln -s /data/media /app/media && chown app /data
COPY --from=ollama /out/ /
COPY --from=gemma --chown=app . /models
COPY --from=ocr --chown=app . /home/app/.paddlex/official_models
COPY --from=postgres /out/ /
COPY --from=packages /install /usr/local
WORKDIR /app
COPY manage.py ./
COPY config config
COPY planner planner
COPY templates templates
COPY ai_service ai_service
COPY --chmod=755 docker/start.sh /start.sh
RUN chown app /home/app/.paddlex
USER app
EXPOSE 8001
VOLUME /data
STOPSIGNAL SIGTERM
HEALTHCHECK --interval=10s --start-period=120s CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8001/health/', timeout=3)"]
CMD ["/start.sh"]
