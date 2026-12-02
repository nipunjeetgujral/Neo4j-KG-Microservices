import copy
from pathlib import Path

import pytest
import yaml

from kg_core.config import ConfigValidationError, load_config, render_docker_compose

ROOT_DIR = Path(__file__).resolve().parent.parent


def _raw_config() -> dict:
    with (ROOT_DIR / "config.yml").open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def test_loads_singular_config_with_canope_rainmaker_and_unique_ports():
    cfg = load_config(ROOT_DIR / "config.yml")

    assert cfg.hardware.gpu_count == 3
    assert len(cfg.llms) == 3

    for auth in cfg.credentials.values():
        assert auth.username == "canope"
        assert auth.password == "rainmaker"

    all_ports = cfg.all_allocated_ports()
    assert len(all_ports) == len(set(all_ports))
    assert 7474 not in all_ports
    assert 7687 not in all_ports
    assert 11434 not in all_ports


def test_rejects_duplicate_port_allocations(tmp_path):
    raw = _raw_config()
    raw["llms"]["chat"]["port"] = raw["llms"]["cypher"]["port"]
    bad_cfg = tmp_path / "bad_ports.yml"
    bad_cfg.write_text(yaml.safe_dump(raw), encoding="utf-8")

    with pytest.raises(ConfigValidationError, match="Duplicate port"):
        load_config(bad_cfg)


def test_rejects_shared_ollama_service_instance(tmp_path):
    raw = copy.deepcopy(_raw_config())
    raw["llms"]["chat"]["port"] = 11499
    raw["llms"]["chat"]["service_name"] = raw["llms"]["cypher"]["service_name"]
    bad_cfg = tmp_path / "shared_ollama.yml"
    bad_cfg.write_text(yaml.safe_dump(raw), encoding="utf-8")

    with pytest.raises(ConfigValidationError, match="Ollama instance"):
        load_config(bad_cfg)


def test_renders_docker_compose_with_dedicated_ollama_per_llm_and_3_h100_gpus():
    cfg = load_config(ROOT_DIR / "config.yml")
    compose = render_docker_compose(cfg, gpu_mode="strict")

    services = compose["services"]
    for llm in cfg.llms.values():
        assert llm.service_name in services
        svc = services[llm.service_name]
        assert f"{llm.port}:{llm.port}" in svc["ports"]
        assert f"OLLAMA_HOST=0.0.0.0:{llm.port}" in svc["environment"]
        devices = svc["deploy"]["resources"]["reservations"]["devices"]
        assert devices[0]["device_ids"] == [llm.gpu_id]

    neo4j_svc = services[cfg.neo4j.service_name]
    assert f"{cfg.neo4j.http_port}:7474" in neo4j_svc["ports"]
    assert f"{cfg.neo4j.bolt_port}:7687" in neo4j_svc["ports"]
    assert neo4j_svc["healthcheck"]["start_period"] == "60s"

    ingest_svc = services[cfg.services["ingestion"].service_name]
    assert any(cfg.volumes["pptx_source_dir"] in v for v in ingest_svc["volumes"])
