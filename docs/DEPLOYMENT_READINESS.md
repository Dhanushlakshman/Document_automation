# Deployment readiness review

Reviewed: 17 December 2026

## Outcome

The application is a strong functional POC, but it is not a production system. Its service boundaries,
tenant filtering, workflow checks, numbering transaction, immutable confirmed documents, migrations,
and document templates are covered by a substantial automated test suite. Streamlit Community Cloud is
suitable for a disposable demonstration after the privacy gate below is resolved.

## Horizontal review: capabilities across the product

| Capability | UI | Service layer | Persistence | Tests | Result |
|---|---|---|---|---|---|
| Authentication and roles | Login and guarded pages | Password hashing and permission checks | Users and role permissions | Positive and negative role tests | POC ready |
| Shipment capture | Assistant and form views | Validated service calls | Tenant-scoped shipment records | Assistant, form, and workflow tests | POC ready |
| Document workflow | Ordered document screens | Draft, check, confirm, amend | Status, snapshots, audit records | Stage 5-7 and amendment tests | POC ready |
| Numbering | Confirmation UI | Issued only in confirm transaction | Series and immutable issues | Concurrency and rollback tests | POC ready on SQLite; PostgreSQL acceptance still required |
| Rules and calculations | Findings shown to users | Decimal calculations and blocking rules | Frozen document snapshots | Rule pass/fail coverage | POC ready |
| DOCX/PDF generation | Preview and downloads | Versioned DOCX plus office conversion | File metadata and local objects | Template and conversion tests | Requires LibreOffice in cloud |
| Search, Q&A, packs | Dashboard/search/downloads | Tenant-aware query and ZIP services | Search index and file records | Search and pack tests | POC ready |
| Optional LLM | Assistant status and proposals | Advisory only; disabled by default | No direct model writes | Model mocked in tests | Safe fallback parser available |

## Vertical review: stack and operations

- Presentation: Streamlit pages call services rather than SQLAlchemy directly. Uploads are limited to
  20 MB for the POC and the sign-in screen warns against real data in a public demo.
- Application: permissions, validation, state transitions, numbering, audit, rendering, and storage are
  separated into focused service modules.
- Data: Alembic migrations and tenant IDs are present. The current SQLite design is appropriate for a
  single-instance demo, not durable multi-user production.
- Files: generated documents and uploads use tenant-filtered metadata and path-containment checks. Local
  storage is ephemeral on Community Cloud.
- Deployment: Python dependencies are declared in `requirements.txt`; `packages.txt` installs LibreOffice.
  Ollama is opt-in because Community Cloud cannot access a developer machine.
- Quality: `pytest` completed with 285 passed and 1 skipped on the review machine. Package resolution and
  compilation passed. The direct dependency audit reported no known vulnerabilities.

## Release gates

1. Privacy: the source checkout contains client documents and real-looking contact, bank, buyer identity,
   and shipment data. `samples/`, `doc/`, databases, uploads, and generated files are excluded from Git.
   Before a public release, the remaining seeded and test data must be sanitized. Alternatively, keep the
   repository and deployed app private.
2. Persistence: Community Cloud does not guarantee local SQLite or file persistence. A restart can erase
   changes and re-seed the demo. Use managed PostgreSQL plus private object storage before accepting real data.
3. Shared demo accounts: published credentials are intentionally insecure and all visitors share the same
   tenant. They must never be used for a production deployment.
4. PDF conversion: validate LibreOffice output in the deployed Linux environment for every document type.
5. Production security: add real identity management, account recovery, rate limiting, session revocation,
   malware scanning for uploads, backups, retention/deletion policies, observability, and an incident plan.
6. Acceptance: confirm regulatory wording, invoice numbering/reset rules, customs-letter cardinality, and
   generated print fidelity with the client before operational use.

## Streamlit Community Cloud deployment

Use `app.py` as the entrypoint and select a supported Python version. No secrets are required for the
disposable SQLite demo. If secrets are added, enter them in Streamlit Cloud settings and never commit
`.streamlit/secrets.toml`. Treat the local database and generated files as temporary.
