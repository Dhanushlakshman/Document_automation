# Export Document Automation POC

A Streamlit application that prepares a scrap-metal exporter's Sales Contract, Proforma Invoice,
Commercial Invoice, Packing List, Customs Letters, Container Details, PSIC draft, Form 6, Form 9, and
Certificate of Origin as Word and PDF documents. A guided assistant collects shipment details; deterministic
rules, calculations, approval workflow, and versioned templates produce the documents.

This is a demonstration, not a production document system. Use synthetic data only. The included demo
accounts are shared and local storage is not durable on Streamlit Community Cloud.

## Run locally on Windows

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
streamlit run app.py
```

The first start migrates and seeds `data/export_docs.db`. In another terminal, run the tests with:

```powershell
.\.venv\Scripts\Activate.ps1
python -m pytest -q
```

Demo sign-ins use clerk, manager, owner, and admin addresses at `firstrecycling.example`, with passwords
`clerk-demo-123`, `manager-demo-123`, `owner-demo-123`, and `admin-demo-123`. Remove these accounts before
any non-demo deployment.

## Optional local language model

The assistant works without a model. To opt in to Ollama for free-form local input, start Ollama and set:

```powershell
$env:LLM_ENABLED = "1"
$env:OLLAMA_MODEL = "phi4-mini:latest"
streamlit run app.py
```

The model can only propose values; application code validates them and the user must explicitly save.
Cloud deployments leave the model disabled because they cannot reach Ollama on your computer.

## Deploy to Streamlit Community Cloud

1. Resolve the privacy gate in [the deployment review](docs/DEPLOYMENT_READINESS.md). A public repository
   must contain synthetic seed/test data only.
2. In Streamlit Community Cloud, create an app from this repository and branch.
3. Set the entrypoint to `app.py` and select a supported Python version.
4. Deploy. `requirements.txt` installs Python packages and `packages.txt` installs LibreOffice for PDF output.
5. Test sign-in, one complete confirmation flow, DOCX/PDF downloads, amendment, and ZIP export in the cloud.

The default SQLite database and generated files are ephemeral: Streamlit Community Cloud may delete them at
any time, after which the app re-creates the seeded demo. For durable or real use, configure managed PostgreSQL
and private object storage; do not accept real uploads while using local storage.

Root-level values entered in Streamlit Cloud's Secrets settings are exposed as environment variables. The
example in `.streamlit/secrets.toml.example` keeps the local model disabled. Never commit `secrets.toml`.

## Deploy with persistent disk (Render or Fly.io)

Both configurations use the Dockerfile and LibreOffice. Set `DATABASE_URL=sqlite:////data/app.db` and
`STORAGE_DIR=/data/files` on a persistent disk. Managed PostgreSQL and object storage are still preferred for
multi-instance or production use.

## Repository layout

- `pages/`: thin Streamlit screens
- `services/`: application, workflow, validation, rendering, and storage logic
- `db/`: SQLAlchemy models, Alembic migrations, and demo seed
- `templates/`: versioned Word templates
- `config/fields.yaml`: field dictionary
- `tests/`: automated behavior and document tests
- `docs/`: architecture and deployment-readiness notes

## Language model on Streamlit Community Cloud

Community Cloud cannot reach the Ollama on your computer. To use an open-source model there, use a hosted
model through an OpenAI-compatible API. In the app's Settings > Secrets add:

```toml
LLM_ENABLED = "1"
LLM_PROVIDER = "openai"
LLM_BASE_URL = "https://<provider>/v1"
LLM_API_KEY = "<your key>"
LLM_MODEL = "<model name>"
```

Only the chat text is sent to the provider, never the database or the documents. The chat page shows which
host receives it. Without these settings, or if the provider fails, the chat falls back to its built-in
parser. The key lives only in the secrets, never in Git.

