# Export Document Automation POC

Read docs/ARCHITECTURE.md before any work. It is the source of truth.
The client's template files are in samples/ and are read-only.

## Rules
1. Streamlit pages never call the database or an LLM. They call services/.
2. Numbers are issued only by services/numbering.py inside the Confirm transaction.
3. The LLM only proposes. Code validates, applies and confirms.
4. Use Decimal for all weights and money.
5. Every table has tenant_id and every query filters on it.
6. Confirmed documents are never updated. Create a revision.
7. Write the test first for numbering and every Layer 1 rule.
8. Do not invent wording for Forms 6, 9, PSIC or COO. Copy it from samples/.
9. Work on one stage at a time. Stop and show test results at the end of each stage.

## Stack
Python, Streamlit, PostgreSQL, SQLAlchemy, Alembic, docxtpl, openpyxl, pdfplumber, pytest.