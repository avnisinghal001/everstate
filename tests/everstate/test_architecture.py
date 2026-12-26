"""Structural laws: dependency direction, determinism, factory behaviour."""

from __future__ import annotations

import ast
import os
import pathlib
import subprocess
import sys

import pytest

from everstate import Settings
from everstate.domain import AdapterUnavailable, ConfigurationError
from everstate.config import EPHEMERAL, PROFILE_DEFAULTS
from everstate.ports import PORT_NAMES
from everstate.registry import PORTS, BuildContext, Registry, registry
from everstate.runtime import Runtime

PKG = pathlib.Path(__file__).resolve().parents[2] / "src" / "everstate"
FORBIDDEN = ("google", "redis", "httpx", "fastapi", "starlette", "firebase", "openai", "mcp", "uvicorn")
# Driven adapters (adapters/) and driving adapters (api/, mcp/, integrations/) are the only places
# allowed to touch SDKs and frameworks; the core never imports them.
EDGES = ("adapters", "api", "mcp", "integrations")


def _imports(path: pathlib.Path) -> set[str]:
    tree = ast.parse(path.read_text())
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module.split(".")[0])
    return names


def _full_imports(path: pathlib.Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            names |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module)
    return names


def test_core_depends_only_on_ports():
    """Dependency inversion: only edge packages import an SDK, framework or network client."""
    offenders = {}
    for path in PKG.rglob("*.py"):
        rel = path.relative_to(PKG)
        if rel.parts[0] in EDGES or rel.name == "cli.py":
            continue
        bad = _imports(path) & set(FORBIDDEN)
        if bad:
            offenders[str(rel)] = sorted(bad)
    assert offenders == {}


def test_core_never_imports_driving_adapters():
    """Dependency direction: api/mcp/integrations depend on the core, never the reverse."""
    offenders = {}
    for path in PKG.rglob("*.py"):
        rel = path.relative_to(PKG)
        if rel.parts[0] in EDGES or rel.name in ("cli.py", "__main__.py"):
            continue
        bad = {m for m in _full_imports(path) if m.split(".")[:2] in (["everstate", e] for e in EDGES[1:])}
        if bad:
            offenders[str(rel)] = sorted(bad)
    assert offenders == {}


def test_hashing_embedder_is_stable_across_processes():
    """Determinism: vectors must not depend on PYTHONHASHSEED (the old hash() bug)."""
    code = "from everstate.adapters.local import HashingEmbedder;print(sum(HashingEmbedder(64).embed_one('Ada prefers Rust')[:8]))"
    outs = set()
    for seed in ("0", "1", "12345"):
        env = {**os.environ, "PYTHONHASHSEED": seed, "PYTHONPATH": str(PKG.parent)}
        outs.add(subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True).stdout)
    assert len(outs) == 1


def test_profiles_resolve_every_port():
    for profile in ("local", "redis", "gcp"):
        s = Settings(profile=profile)
        assert all(s.describe()[p] for p in PORT_NAMES)
    assert Settings(profile="gcp").ephemeral_ports() == {}
    assert set(Settings(profile="local").ephemeral_ports()) == {
        "store", "index", "cache", "events", "directory", "embedder", "llm"}


def test_cloud_run_refuses_ephemeral_adapters():
    """OPS-01: production must never silently run on in-process adapters."""
    with pytest.raises(ConfigurationError, match="refusing to start on Cloud Run"):
        Settings(profile="local").check_deployable({"K_SERVICE": "everstate"})
    Settings(profile="local").check_deployable({})                                  # laptops are fine
    Settings(profile="local", allow_ephemeral=True).check_deployable({"K_SERVICE": "x"})   # explicit demo opt-in
    Settings(profile="gcp").check_deployable({"K_SERVICE": "everstate"})
    with pytest.raises(ConfigurationError):
        Settings(profile="gcp", cache="memory").check_deployable({"K_SERVICE": "x"})   # per-instance cache


def test_env_overrides_and_aliases():
    s = Settings.from_env({"EVERSTATE_PROFILE": "gcp", "EVERSTATE_EMBEDDER": "ollama",
                           "GOOGLE_CLOUD_PROJECT": "p1", "EVERSTATE_EMBED_DIMENSIONS": "512",
                           "EVERSTATE_REDIS_URL": "redis://10.0.0.3:6379/0"})
    assert (s.store, s.embedder, s.google.project, s.embedding.dimensions, s.redis.url) == (
        "spanner", "ollama", "p1", 512, "redis://10.0.0.3:6379/0")


def test_registry_is_open_for_extension():
    reg = Registry()

    @reg.register("cache", "custom")
    def build(settings, ctx):
        return "custom-cache"

    assert reg.build("cache", "custom", Settings(), BuildContext()) == "custom-cache"
    with pytest.raises(ConfigurationError):
        reg.build("cache", "nope", Settings(), BuildContext())
    with pytest.raises(ConfigurationError):
        reg.register("not-a-port", "x")


def test_every_registered_adapter_resolves_or_reports_missing_dependency():
    for port in ("embedder", "llm", "store", "index", "cache", "events"):
        for name in registry.names(port):
            target = registry._entries[(port, name)]
            if isinstance(target, str):
                try:
                    Registry._resolve(target)
                except AdapterUnavailable:
                    pass   # optional extra not installed: acceptable, must be explicit


def test_cli_prints_ddl_and_health(capsys, monkeypatch):
    from everstate.cli import main

    monkeypatch.setenv("EVERSTATE_PROFILE", "local")
    assert main(["ddl"]) == 0
    out = capsys.readouterr().out
    assert "CREATE TABLE EverstateMemories" in out and "CREATE TABLE EverstateEvents" in out
    assert "CREATE VECTOR INDEX" not in out
    assert main(["health"]) == 0 and '"ok": true' in capsys.readouterr().out


def test_serve_refuses_ephemeral_profile_on_cloud_run(monkeypatch, capsys):
    from everstate.cli import main

    monkeypatch.setenv("K_SERVICE", "everstate-console")
    monkeypatch.delenv("EVERSTATE_PROFILE", raising=False)
    assert main(["serve", "--port", "0"]) == 2
    assert "refusing to start on Cloud Run" in capsys.readouterr().err


def test_port_names_have_one_source_of_truth():
    """Settings, profiles, registry and runtime all derive from everstate.ports.PORT_NAMES."""
    assert PORT_NAMES == ("store", "index", "cache", "events", "directory", "embedder", "llm", "researcher")
    assert list(Settings().describe()) == ["profile", *PORT_NAMES]      # user-visible order is unchanged
    assert PORTS is PORT_NAMES
    assert all(set(defaults) == set(PORT_NAMES) for defaults in PROFILE_DEFAULTS.values())
    assert set(EPHEMERAL) <= set(PORT_NAMES)
    assert set(PORT_NAMES) <= set(Settings.model_fields)
    assert set(PORT_NAMES) <= set(Runtime.__dataclass_fields__)
    for defaults in PROFILE_DEFAULTS.values():                           # every default adapter is registered
        assert all(name in registry.names(port) for port, name in defaults.items())
    with pytest.raises(ConfigurationError, match="expected one of"):
        registry.build("not-a-port", "x", Settings(), BuildContext())
