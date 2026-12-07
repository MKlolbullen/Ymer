# Local AI

[Home](Home.md) · [Living Specs](Living-Specs.md)

![Ask AI](../assets/screenshots/ai-ask.png)

Ymer supports hosted chat profiles and administrator-configured local endpoints
using the Ollama/vLLM OpenAI-compatible API. Set YMER_AI_MODELS to a JSON list,
for example:

```json
[
  {
    "id": "local-qwen",
    "label": "Local Qwen",
    "provider": "local",
    "model": "qwen3",
    "base_url": "http://ollama:11434",
    "embed_model": "nomic-embed-text"
  }
]
```

Open account AI settings, test the connection and set the model as default.
Ask AI and writing assist support local overrides. Factory projects can pin
local catalog entries for planning and building. A connection probe uses
synthetic inputs and tests chat, embeddings and tool calls; it cannot establish
a context window reliably. No silent cloud fallback.

Local endpoints are owned by the installation administrator. API keys may be
referenced using api_key_env; do not put credentials in the catalog or browser.
Embeddings remain installation-wide; configure YMER_AI_EMBEDDING_PROVIDER=local
and YMER_AI_LOCAL_EMBEDDING_ID=local-qwen. Restart API and workers together and
run the existing ai-reindex command. Container localhost is not host localhost.
Live model compatibility remains dependent on the actual inference server/model.

![Writing assist](../assets/screenshots/ai-assist.png)
