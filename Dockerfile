FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY nexus nexus
COPY corpus.txt .
RUN python -m grpc_tools.protoc -I. --python_out=. --grpc_python_out=. nexus/api.proto \
    && mkdir /data && chown 10001:10001 /data
USER 10001:10001
ENTRYPOINT ["python", "-B", "-m", "nexus.server", "--listen", "0.0.0.0:50051"]
