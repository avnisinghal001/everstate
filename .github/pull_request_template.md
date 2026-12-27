## What changed

## Why

## Checklist
- [ ] `make test` passes (and `make emulators test-all` for storage changes)
- [ ] `cd web && npm run typecheck && npm run build` pass for dashboard changes
- [ ] New behaviour has a test (untrusted callers go through `MemoryService`; see `docs/ARCHITECTURE.md`)
- [ ] Docs updated if configuration or the API changed
