# Neo4j Knowledge Graph & Local LLM Microservice Architecture

Ontology-driven Docker microservice platform enabling natural-language chat, automatic read-only Neo4j Cypher generation, schema validation, and idempotent PPTX/IR ingestion across dedicated per-LLM Ollama instances.

## Architecture & Port Allocations

All settings—LLM models, usernames (`canope`), passwords (`rainmaker`), non-overlapping ports, GPU assignments (`3x NVIDIA H100`), and host volume paths—are governed by the single file [`config.yml`](./config.yml).

| Service | Container | Host Port | Container Port | GPU | Responsibility |
| :--- | :--- | :---: | :---: | :---: | :--- |
| **Neo4j Browser** | `kg-neo4j` | `7480` | `7474` | — | Graph HTTP Explorer |
| **Neo4j Bolt** | `kg-neo4j` | `7690` | `7687` | — | Graph Bolt Protocol (`canope`/`rainmaker`) |
| **Ollama (Cypher)** | `ollama-cypher` | `11440` | `11440` | `GPU 0` | Dedicated Text-to-Cypher Local LLM (`nemotron-3-nano:30b`) |
| **Ollama (Chat)** | `ollama-chat` | `11441` | `11441` | `GPU 1` | Dedicated Chat Liaison Local LLM (`gemma4:31b`) |
| **Ollama (Semantic)** | `ollama-semantic` | `11442` | `11442` | `GPU 2` | Dedicated Semantic Validator Local LLM (`gemma4:12B`) |
| **Ingestion Service** | `ingestion-service` | `8101` | `8101` | — | PPTX $\rightarrow$ IR v2 $\rightarrow$ Ontology Triplets $\rightarrow$ Neo4j MERGE |
| **Cypher Service** | `cypher-service` | `8102` | `8102` | — | Ontology schema prompt, Text-to-Cypher, read-only guardrails |
| **Chat Service** | `chat-service` | `8103` | `8103` | — | Multi-turn GraphRAG & Cypher orchestration API |
| **Web Studio UI** | `web-ui` | `8180` | `8180` | — | Browser Chat UI, Live Cypher Console, Ontology Viewer, LLM Switcher |

## Quick Start (3x NVIDIA H100 Server)

```bash
# 1. Validate config.yml and regenerate docker-compose.yml
python3 -m kg_core.config sync --config config.yml --output docker-compose.yml --gpu-mode strict

# 2. Launch the microservice cluster
docker compose up -d --build

# 3. Pull configured models into each isolated Ollama instance (first boot)
docker exec ollama-cypher ollama pull nemotron-3-nano:30b
docker exec ollama-chat ollama pull gemma4:31b
docker exec ollama-semantic ollama pull gemma4:12B

# 4. Open Web Studio at http://localhost:8180 (login: canope / rainmaker)
#    or chat from CLI:
python3 liaison.py --chat
```

## Testing & CI/CD

```bash
# Lint & static checks
ruff check kg_core services tests

# Unit, Ontology Guard, & FastAPI Contract Suite
pytest -v

# Full Docker Compose Integration E2E Test
docker compose -f docker-compose.ci.yml up -d --build
KG_RUN_E2E=1 pytest -m e2e -v
docker compose -f docker-compose.ci.yml down -v
```
