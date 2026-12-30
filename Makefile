PY = .venv/bin/python
.PHONY: setup proto test check
setup:
	python3 -m venv .venv
	$(PY) -m pip install -r requirements.txt
	$(MAKE) proto

proto:
	$(PY) -m grpc_tools.protoc -I. --python_out=. --grpc_python_out=. nexus/api.proto

test: proto
	$(PY) -m pytest -q

check: test
	.venv/bin/ruff check nexus tests benchmarks --extend-exclude 'api_pb2*.py'
	.venv/bin/ruff format --check nexus tests benchmarks --extend-exclude 'api_pb2*.py'
