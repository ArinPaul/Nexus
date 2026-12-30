FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 TOKENIZERS_PARALLELISM=false HOME=/home/user
RUN apt-get update && apt-get install -y --no-install-recommends curl openssl libgomp1 ca-certificates \
    && rm -rf /var/lib/apt/lists/* && useradd -m -u 1000 user
WORKDIR /home/user/app
COPY requirements*.txt ./
RUN pip install --no-cache-dir -r requirements.txt -r requirements-vector.txt waitress==3.0.2
COPY --chown=user:user nexus/ nexus/
COPY --chown=user:user corpus.txt .
RUN chown user:user .
USER user
RUN python -m grpc_tools.protoc -I. --python_out=. --grpc_python_out=. nexus/api.proto && python -m nexus.vectors
COPY --chown=user:user dashboard/__init__.py dashboard/catalog.py dashboard/cluster.py dashboard/
RUN python -m dashboard.catalog
COPY --chown=user:user dashboard/ dashboard/
COPY --chown=user:user benchmarks/ benchmarks/
RUN python -m dashboard.trace
EXPOSE 7860
CMD ["python","-m","dashboard.public"]
