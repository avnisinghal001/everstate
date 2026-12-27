# Contributing to Everstate

Thanks for helping. Everstate is a small, opinionated codebase; the fastest way to a
merged change is to keep it focused and tested.

## Set up

```bash
make install                 # uv sync --extra dev + web + landing dependencies
make test                    # in-process suite; Redis / Spanner emulator / Ollama tests skip themselves
make emulators test-all      # the same suite against Redis 8 and the Cloud Spanner emulator (Docker)
```

Optional, for semantic retrieval and benchmarks: `make simulator-native` or `make simulator`.

## Ground rules

1. **Respect the laws.** [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) lists the invariants
   (dependency inversion, tenant isolation, no ungated writes, supersede-never-overwrite, ...).
   Each has a test; a change that weakens one needs a strong argument.
2. **SDKs live at the edges only** (`adapters/`, `api/`, `mcp/`, `integrations/`). The core
   imports no database, cloud client or web framework, and never imports a driving adapter.
3. **Untrusted callers go through `MemoryService`.** New endpoints or tools must not call the
   engine directly; authorization belongs in `policy.authorize`, tested as a table.
4. **New adapter?** Implement the port, then run the public contract kit
   (`everstate.testing`). See [docs/ADAPTERS.md](docs/ADAPTERS.md).
5. **Numbers need receipts.** Any performance or quality claim must come from
   `python -m benchmarks.run`, with model ids pinned in the results file.
6. **Dashboard changes:** `cd web && npm test && npm run typecheck && npm run build` (`npm test` needs Node 22.18+).

## Pull requests

- Branch from `main`, keep PRs small, describe the *why*.
- CI runs the Python tests, the console typecheck/build and the landing build.
- Never commit `.env`, service-account keys, `terraform.tfvars` or Terraform state.

By contributing you agree that your contribution is licensed under Apache 2.0.
