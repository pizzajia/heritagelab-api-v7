FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MALLOC_ARENA_MAX=2
WORKDIR /app
COPY backend/requirements-base.txt backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt && useradd -u 10001 -m runner
COPY prototype prototype
RUN python -c "import prototype.papercut.render"
ENV CORS_ALLOW_ORIGINS=https://app-gso836vbggsh-vitesandbox-bj-3.miaoda.cn
COPY backend/requirements-account.txt /app/requirements-account.txt
RUN pip install --no-cache-dir --prefer-binary -r requirements-account.txt
COPY backend backend
COPY frontend frontend
COPY data data
COPY adapter adapter
COPY miaoda dist/public
COPY frontend/css dist/public/css
COPY frontend/assets dist/public/assets
COPY frontend/favicon.ico frontend/favicon.svg frontend/asset-versions.json dist/public/
RUN cp dist/public/js/runtime-config.js dist/public/js/public-runtime.js && sed -i 's@/js/runtime-config.js@/js/public-runtime.js@g' dist/public/index.html dist/public/pages/*.html
COPY init_public_data.py serve.py ./
CMD ["python","serve.py"]
