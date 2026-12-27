# Security policy

## Reporting a vulnerability

Please **do not open a public issue** for security problems. Use GitHub's private
vulnerability reporting (the repository's **Security → Report a vulnerability** tab).
Include reproduction steps and the affected version. You will get an acknowledgement
within a few days.

## Scope notes

- Tenant and user identity must always come from authentication, never from request bodies.
  Every operation is authorized by `everstate.policy.authorize`; bypasses are in scope and high priority.
- Deletion (`forget`) must reach the store, older versions, source events, the vector index and caches.
- Agents (MCP, ADK) can only *propose* memory; a path that lets an agent write recallable memory
  without approval is in scope.
- The `local` profile and "Continue as local developer" are for development only. Both are refused
  on Cloud Run; do not expose a local instance to a network.

## Secrets

`.env`, service-account keys and `terraform.tfvars` are git-ignored. If you committed a
credential by mistake, rotate it immediately; removing it from history is not enough.
