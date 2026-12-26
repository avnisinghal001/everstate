# Everstate developer shortcuts. `make help` lists everything.
.PHONY: help install api web build test test-all typecheck simulator simulator-native emulators bench bench-full landing landing-build clean

help:            ## show targets
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | sed 's/:.*## /\t/' | column -t -s "$$(printf '\t')"

install:         ## python (all extras) + web + landing dependencies
	uv sync --extra dev
	cd web && npm install
	cd landing && npm install

api:             ## the service on :8080 (local profile: in-memory, offline models)
	PYTHONPATH=src .venv/bin/python -m everstate serve --reload --port 8080

web:             ## dashboard with HMR on :5173 (proxies /api to :8080)
	cd web && npm run dev

build:           ## production dashboard bundle (served by the API from web/dist)
	cd web && npm run build

typecheck:
	cd web && npm run typecheck

test:            ## the suite; Redis / Spanner emulator / Ollama tests skip when absent
	.venv/bin/python -m pytest -q -rs

emulators:       ## Redis 8 + Cloud Spanner emulator in Docker for the full suite
	docker run -d --rm --name everstate-redis -p 6379:6379 redis:8.2 redis-server --save "" --appendonly no
	docker run -d --rm --name everstate-spanner -p 9010:9010 -p 9020:9020 gcr.io/cloud-spanner-emulator/emulator

test-all:        ## the suite against Redis and the Spanner emulator (run `make emulators` first)
	EVERSTATE_TEST_REDIS_URL=redis://localhost:6379/0 SPANNER_EMULATOR_HOST=localhost:9010 .venv/bin/python -m pytest -q -rs

simulator:       ## local stack in Docker: Redis 8 + Ollama with EmbeddingGemma
	docker compose up -d redis ollama
	docker compose exec ollama ollama pull embeddinggemma

simulator-native: ## same stack without Docker (Homebrew redis + ollama)
	redis-server --port 6379 --save "" --appendonly no --daemonize yes
	pgrep -x ollama >/dev/null || (nohup ollama serve >/tmp/ollama.log 2>&1 &) ; sleep 2
	ollama pull embeddinggemma

bench:           ## quick benchmark: hashing embedder, in-process (+ Redis if reachable)
	PYTHONPATH=src .venv/bin/python -m benchmarks.run

bench-full:      ## + EmbeddingGemma and 1k/10k scaling (needs `make simulator`)
	PYTHONPATH=src .venv/bin/python -m benchmarks.run --embedders hashing,ollama --scale 1000,10000

landing:         ## marketing site with HMR
	cd landing && npm run dev

landing-build:   ## static marketing site
	cd landing && npm run build

clean:
	rm -rf web/dist landing/dist .pytest_cache
	find . -name "__pycache__" -type d -prune -exec rm -rf {} +
