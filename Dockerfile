FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MALLOC_ARENA_MAX=2
WORKDIR /app
COPY backend/requirements.txt backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt && useradd -u 10001 -m runner
COPY prototype prototype
RUN python -c "import prototype.papercut.render"
ENV CORS_ALLOW_ORIGINS=https://app-gso836vbggsh-vitesandbox-bj-3.miaoda.cn
COPY backend backend
COPY frontend frontend
COPY data data
COPY adapter adapter
COPY miaoda miaoda
COPY build_public.py ./
RUN python build_public.py
COPY init_public_data.py serve.py ./
CMD ["python","serve.py"]
