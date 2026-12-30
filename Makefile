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
	.venv/bin/ruff check nexus tests benchmarks dashboard deploy/huggingface deploy/static --extend-exclude 'api_pb2*.py'
	.venv/bin/ruff format --check nexus tests benchmarks dashboard deploy/huggingface deploy/static --extend-exclude 'api_pb2*.py'

.PHONY: dashboard
dashboard: proto
	OMP_NUM_THREADS=1 $(PY) -m dashboard

.PHONY: space-image space-publish
space-image:
	@set -e; tmp=$$(mktemp -d); \
	$(PY) deploy/huggingface/package.py "$$tmp/space"; \
	docker build -t nexus-search:space "$$tmp/space"

HF_SPACE ?= ArinPaul56/nexus-search
.PHONY: space-export
space-export:
	mkdir -p data
	docker run --rm -i --network none nexus-search:space python - < deploy/static/export.py > data/space-export.json.tmp
	mv data/space-export.json.tmp data/space-export.json

space-publish:
	$(PY) -m deploy.static.publish --space "$(HF_SPACE)"
