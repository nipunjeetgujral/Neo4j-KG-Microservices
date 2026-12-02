from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, ValidationError


class ConfigValidationError(ValueError):
    """Raised when config.yml violates port, credential, or LLM isolation rules."""


class ProjectConfig(BaseModel):
    name: str = "kg-microservices"
    network_name: str = "kg_microservice_net"


class HardwareConfig(BaseModel):
    gpu_enabled: bool = True
    gpu_count: int = 3
    gpu_model: str = "NVIDIA H100"


class CredentialEntry(BaseModel):
    username: str
    password: str


class Neo4jConfig(BaseModel):
    service_name: str = "kg-neo4j"
    image: str = "neo4j:community"
    host: str = "kg-neo4j"
    http_port: int = 7480
    bolt_port: int = 7690
    database: str = "neo4j"

    @property
    def bolt_uri(self) -> str:
        override = os.environ.get("KG_NEO4J_URI")
        if override:
            return override
        in_container = os.environ.get("KG_IN_DOCKER", "").lower() in ("1", "true", "yes")
        if in_container:
            return f"bolt://{self.host}:7687"
        return f"bolt://localhost:{self.bolt_port}"


class LLMInstanceConfig(BaseModel):
    role: str
    model: str
    service_name: str
    image: str = "ollama/ollama:latest"
    host: str
    port: int
    gpu_id: str
    temperature: float = 0.0
    volume_key: str

    def base_url(self) -> str:
        override = os.environ.get(f"KG_OLLAMA_{self.service_name.upper().replace('-', '_')}_URL")
        if override:
            return override
        in_container = os.environ.get("KG_IN_DOCKER", "").lower() in ("1", "true", "yes")
        target_host = self.host if in_container else "localhost"
        return f"http://{target_host}:{self.port}"


class ServiceEndpointConfig(BaseModel):
    service_name: str
    host: str
    port: int

    def base_url(self) -> str:
        override = os.environ.get(f"KG_SVC_{self.service_name.upper().replace('-', '_')}_URL")
        if override:
            return override
        in_container = os.environ.get("KG_IN_DOCKER", "").lower() in ("1", "true", "yes")
        target_host = self.host if in_container else "localhost"
        return f"http://{target_host}:{self.port}"


class AppConfig(BaseModel):
    project: ProjectConfig = Field(default_factory=ProjectConfig)
    hardware: HardwareConfig = Field(default_factory=HardwareConfig)
    credentials: dict[str, CredentialEntry]
    neo4j: Neo4jConfig
    llms: dict[str, LLMInstanceConfig]
    services: dict[str, ServiceEndpointConfig]
    volumes: dict[str, str]

    def port_allocation_map(self) -> list[tuple[str, int]]:
        allocations: list[tuple[str, int]] = [
            (f"{self.neo4j.service_name}.http_port", self.neo4j.http_port),
            (f"{self.neo4j.service_name}.bolt_port", self.neo4j.bolt_port),
        ]
        for key, llm in self.llms.items():
            allocations.append((f"llms.{key}.port", llm.port))
        for key, svc in self.services.items():
            allocations.append((f"services.{key}.port", svc.port))
        return allocations

    def all_allocated_ports(self) -> list[int]:
        return [p for _, p in self.port_allocation_map()]

    def validate_invariants(self) -> None:
        seen_ports: dict[int, str] = {}
        for label, port in self.port_allocation_map():
            if port <= 0 or port > 65535:
                raise ConfigValidationError(f"Invalid TCP port {port} for {label}")
            if port in seen_ports:
                raise ConfigValidationError(
                    f"Duplicate port allocation {port} shared by {seen_ports[port]} and {label}"
                )
            seen_ports[port] = label

        seen_ollama_services: dict[str, str] = {}
        seen_ollama_hosts: dict[str, str] = {}
        seen_ollama_volumes: dict[str, str] = {}
        seen_ollama_gpus: dict[str, str] = {}
        enforce_unique_gpu = self.hardware.gpu_enabled and self.hardware.gpu_count >= len(self.llms)
        for key, llm in self.llms.items():
            if llm.service_name in seen_ollama_services:
                raise ConfigValidationError(
                    f"Each local LLM must run in its own Ollama instance: "
                    f"'{key}' and '{seen_ollama_services[llm.service_name]}' share {llm.service_name}"
                )
            seen_ollama_services[llm.service_name] = key
            endpoint = f"{llm.host}:{llm.port}"
            if endpoint in seen_ollama_hosts:
                raise ConfigValidationError(
                    f"Each local LLM must run in its own Ollama instance: duplicate endpoint {endpoint}"
                )
            seen_ollama_hosts[endpoint] = key
            if llm.volume_key not in self.volumes:
                raise ConfigValidationError(f"LLM '{key}' references unknown volume_key '{llm.volume_key}'")
            if llm.volume_key in seen_ollama_volumes:
                raise ConfigValidationError(
                    f"LLM '{key}' and '{seen_ollama_volumes[llm.volume_key]}' share volume_key '{llm.volume_key}'"
                )
            seen_ollama_volumes[llm.volume_key] = key
            if enforce_unique_gpu:
                if llm.gpu_id in seen_ollama_gpus:
                    raise ConfigValidationError(
                        f"LLM '{key}' and '{seen_ollama_gpus[llm.gpu_id]}' share GPU '{llm.gpu_id}'"
                    )
                seen_ollama_gpus[llm.gpu_id] = key

        required_creds = {"neo4j", "ingestion_service", "cypher_service", "chat_service", "web_ui"}
        missing = required_creds - set(self.credentials.keys())
        if missing:
            raise ConfigValidationError(f"Missing credential entries in config.yml: {sorted(missing)}")
        for name, cred in self.credentials.items():
            if not cred.username.strip() or not cred.password.strip():
                raise ConfigValidationError(f"Empty username or password for '{name}'")
        neo_cred = self.credentials["neo4j"]
        forbidden_pw_chars = ("'", '"', "`", "$", "\\", "\n", "\r", ";", " ", "&", "|", "(", ")", "<", ">")
        if not neo_cred.username.replace("_", "").isalnum() or any(
            ch in neo_cred.password for ch in forbidden_pw_chars
        ):
            raise ConfigValidationError("Unsafe shell/Cypher characters in neo4j credentials")


def default_config_path() -> Path:
    env_path = os.environ.get("KG_CONFIG_PATH")
    if env_path:
        return Path(env_path)
    return Path(__file__).resolve().parent.parent / "config.yml"


def load_config(path: str | Path | None = None) -> AppConfig:
    target = Path(path) if path is not None else default_config_path()
    if not target.exists():
        raise FileNotFoundError(f"Configuration file not found: {target}")
    with target.open("r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh)
    try:
        cfg = AppConfig.model_validate(raw)
    except ValidationError as exc:
        raise ConfigValidationError(str(exc)) from exc
    cfg.validate_invariants()
    return cfg


def render_docker_compose(cfg: AppConfig, gpu_mode: str = "strict") -> dict[str, Any]:
    """Render a complete Docker Compose specification directly from AppConfig.

    gpu_mode:
      - "strict": Pin each Ollama container to its dedicated H100 gpu_id (production 3x H100).
      - "single": Pin all Ollama containers to GPU "0" (1-GPU workstation).
      - "none":   CPU-only mode (GitHub Actions CI).
    """
    net = cfg.project.network_name
    neo4j_cred = cfg.credentials["neo4j"]

    services: dict[str, Any] = {}

    services[cfg.neo4j.service_name] = {
        "image": cfg.neo4j.image,
        "container_name": cfg.neo4j.service_name,
        "entrypoint": ["/bin/bash", "/custom-entrypoint.sh"],
        "ports": [
            f"{cfg.neo4j.http_port}:7474",
            f"{cfg.neo4j.bolt_port}:7687",
        ],
        "environment": [
            f"NEO4J_AUTH=neo4j/{neo4j_cred.password}",
            f"KG_NEO4J_APP_USER={neo4j_cred.username}",
            f"KG_NEO4J_APP_PASSWORD={neo4j_cred.password}",
        ],
        "volumes": [
            f"{cfg.volumes['neo4j_data_dir']}:/data",
            "./services/neo4j_bootstrap/entrypoint_with_user.sh:/custom-entrypoint.sh:ro",
        ],
        "healthcheck": {
            "test": [
                "CMD-SHELL",
                f"cypher-shell -u '{neo4j_cred.username}' -p '{neo4j_cred.password}' 'RETURN 1' || exit 1",
            ],
            "interval": "15s",
            "timeout": "10s",
            "retries": 10,
            "start_period": "60s",
        },
        "networks": [net],
        "restart": "unless-stopped",
    }

    for _key, llm in cfg.llms.items():
        vol_host = cfg.volumes[llm.volume_key]
        ollama_svc: dict[str, Any] = {
            "image": llm.image,
            "container_name": llm.service_name,
            "ports": [f"{llm.port}:{llm.port}"],
            "environment": [
                f"OLLAMA_HOST=0.0.0.0:{llm.port}",
            ],
            "volumes": [
                f"{vol_host}:/root/.ollama",
            ],
            "networks": [net],
            "restart": "unless-stopped",
        }
        if cfg.hardware.gpu_enabled and gpu_mode != "none":
            target_gpu = "0" if gpu_mode == "single" else str(llm.gpu_id)
            ollama_svc["environment"].append(f"NVIDIA_VISIBLE_DEVICES={target_gpu}")
            ollama_svc["deploy"] = {
                "resources": {
                    "reservations": {
                        "devices": [
                            {
                                "driver": "nvidia",
                                "device_ids": [target_gpu],
                                "capabilities": ["gpu"],
                            }
                        ]
                    }
                }
            }
        services[llm.service_name] = ollama_svc

    common_env = [
        "KG_IN_DOCKER=1",
        "KG_CONFIG_PATH=/app/config.yml",
        "KG_ONTOLOGY_PATH=/data/ontology.yaml",
    ]
    ollama_deps = {llm.service_name: {"condition": "service_started"} for llm in cfg.llms.values()}

    ingest_cfg = cfg.services["ingestion"]
    services[ingest_cfg.service_name] = {
        "build": {"context": ".", "dockerfile": "services/ingestion_service/Dockerfile"},
        "container_name": ingest_cfg.service_name,
        "ports": [f"{ingest_cfg.port}:{ingest_cfg.port}"],
        "environment": [
            *common_env,
            "KG_PPTX_SOURCE_DIR=/data/pptx",
            "KG_STRUCTURED_IR_DIR=/data/structured_ir",
            "KG_TRIPLETS_DIR=/data/semantic_triplets",
            "KG_GRAPH_JSON_PATH=/data/semantic_triplets/knowledge_graph.json",
        ],
        "volumes": [
            "./config.yml:/app/config.yml:ro",
            f"{cfg.volumes['ontology_file']}:/data/ontology.yaml:ro",
            f"{cfg.volumes['pptx_source_dir']}:/data/pptx:ro",
            f"{cfg.volumes['structured_ir_dir']}:/data/structured_ir",
            f"{cfg.volumes['triplets_dir']}:/data/semantic_triplets",
        ],
        "depends_on": {
            cfg.neo4j.service_name: {"condition": "service_started"},
            **ollama_deps,
        },
        "networks": [net],
        "restart": "unless-stopped",
    }

    cypher_cfg = cfg.services["cypher"]
    services[cypher_cfg.service_name] = {
        "build": {"context": ".", "dockerfile": "services/cypher_service/Dockerfile"},
        "container_name": cypher_cfg.service_name,
        "ports": [f"{cypher_cfg.port}:{cypher_cfg.port}"],
        "environment": common_env,
        "volumes": [
            "./config.yml:/app/config.yml:ro",
            f"{cfg.volumes['ontology_file']}:/data/ontology.yaml:ro",
        ],
        "depends_on": {
            cfg.neo4j.service_name: {"condition": "service_started"},
            **ollama_deps,
        },
        "networks": [net],
        "restart": "unless-stopped",
    }

    chat_cfg = cfg.services["chat"]
    services[chat_cfg.service_name] = {
        "build": {"context": ".", "dockerfile": "services/chat_gateway/Dockerfile"},
        "container_name": chat_cfg.service_name,
        "command": [
            "uvicorn",
            "services.chat_gateway.app:create_chat_api_app",
            "--factory",
            "--host",
            "0.0.0.0",
            "--port",
            str(chat_cfg.port),
        ],
        "ports": [f"{chat_cfg.port}:{chat_cfg.port}"],
        "environment": common_env,
        "volumes": [
            "./config.yml:/app/config.yml:ro",
            f"{cfg.volumes['ontology_file']}:/data/ontology.yaml:ro",
        ],
        "depends_on": {
            cypher_cfg.service_name: {"condition": "service_started"},
            ingest_cfg.service_name: {"condition": "service_started"},
            **ollama_deps,
        },
        "networks": [net],
        "restart": "unless-stopped",
    }

    ui_cfg = cfg.services["web_ui"]
    services[ui_cfg.service_name] = {
        "build": {"context": ".", "dockerfile": "services/chat_gateway/Dockerfile"},
        "container_name": ui_cfg.service_name,
        "command": [
            "uvicorn",
            "services.chat_gateway.app:create_web_ui_app",
            "--factory",
            "--host",
            "0.0.0.0",
            "--port",
            str(ui_cfg.port),
        ],
        "ports": [f"{ui_cfg.port}:{ui_cfg.port}"],
        "environment": common_env,
        "volumes": [
            "./config.yml:/app/config.yml:ro",
            f"{cfg.volumes['ontology_file']}:/data/ontology.yaml:ro",
        ],
        "depends_on": {
            chat_cfg.service_name: {"condition": "service_started"},
        },
        "networks": [net],
        "restart": "unless-stopped",
    }

    return {
        "services": services,
        "networks": {
            net: {"driver": "bridge"},
        },
    }


def write_docker_compose_file(
    cfg: AppConfig,
    output_path: str | Path,
    gpu_mode: str = "strict",
) -> Path:
    dest = Path(output_path)
    port_summary = ", ".join(f"{name}={port}" for name, port in cfg.port_allocation_map())
    header = (
        "# AUTO-GENERATED FROM config.yml (`python -m kg_core.config sync`)\n"
        "# Non-overlapping port allocations (avoids host 7474/7687/11434/18434):\n"
        f"#   {port_summary}\n\n"
    )
    compose_dict = render_docker_compose(cfg, gpu_mode=gpu_mode)
    dest.write_text(header + yaml.safe_dump(compose_dict, sort_keys=False), encoding="utf-8")
    return dest


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate config.yml and sync Docker Compose")
    parser.add_argument("action", choices=["validate", "sync"], default="sync", nargs="?")
    parser.add_argument("--config", default=str(default_config_path()))
    parser.add_argument("--output", default="docker-compose.yml")
    parser.add_argument("--gpu-mode", choices=["strict", "single", "none"], default="strict")
    args = parser.parse_args()

    cfg = load_config(args.config)
    if args.action == "sync":
        out = write_docker_compose_file(cfg, args.output, gpu_mode=args.gpu_mode)
        print(f"Synced {out} from {args.config} (gpu_mode={args.gpu_mode})")
    else:
        print(f"Config valid: {len(cfg.all_allocated_ports())} unique ports allocated.")


if __name__ == "__main__":
    main()
