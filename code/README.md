# Invoice exception desk

A multi-agent invoice verification system that checks invoices against purchase orders, goods receipt notes, vendor records, signed agreements and AP policy. It produces a pay, hold or escalate recommendation with supporting evidence and a human approval indicator.

## Set up and run

Clone the submission repository and open the `code/` directory. Use Python 3.12.

```bash
python -m venv .venv
```

Activate the environment on Windows PowerShell:

```powershell
.\.venv\Scripts\Activate.ps1
```

Install the pinned dependencies:

```bash
python -m pip install -r requirements.txt
```

Copy `.env.example` to `.env` and configure `GROQ_API_KEY` and `GROQ_BASE_URL` using the provided environment template. Keep API keys out of Git. Preserve the original starter data and configure `DATA_DIR` as required by the starter instructions.

Run an invoice case (replace the example path with an existing case file):

```bash
python -m app run --case tests/cases/<case-file>.json --out out/result.json
```

Evaluate the custom test suite:

```bash
python -m app eval --cases tests/cases
```

Run the deterministic regression baseline without model calls:

```bash
python -m app eval --cases tests/cases --no-llm
```

## Design

The system uses LangGraph to coordinate four specialist agents. The orchestrator probes data availability through tools and requests a structured execution plan from the model. A deterministic coverage guard ensures the plan cannot omit applicable checks or reduce required investigation depth. Selected agents execute concurrently; the plan is a selection, not a sequential execution order.

| Agent | Responsibility |
| --- | --- |
| Risk and Fraud | Duplicate invoices, blocked vendors and recent bank account changes |
| PO and Delivery | Unknown purchase orders, missing goods receipts and quantity shortages |
| Pricing | Price variance, signed agreements, effective dates and vendor claims |
| Tax Verification | GST rate and amount checks |

The planner selects agents and investigation depth according to available evidence. For example, an unknown PO makes price comparison unavailable, but independent tax and risk checks still run. Agreement or email evidence can require deeper investigation. A confirmed violation does not stop other applicable checks.

Python handles arithmetic, thresholds, policy precedence and the final decision. Models support planning, document interpretation and contextual review. Pricing reasoning can flag contradictory evidence as unresolved; the other specialist model reviews are advisory in the reviewed implementation. This avoids giving a probabilistic model authority over explicit financial rules.

The adjudicator combines findings, applies policy precedence, records secondary reasons and calculates `needs_human`. Holds and escalations require human review, as do pay recommendations above ₹5,00,000. This is a recommendation system, not an actual payment execution or interactive approval workflow.

See [architecture diagram](docs/architecture.md).

## Tools

Agents obtain source data through the tool layer rather than querying source files directly. SQLite connections are read-only and thread-local for concurrent execution.

| Tool capability | Input | Returned evidence |
| --- | --- | --- |
| Invoice lookup | Invoice identifier | Header, lines, quantities, amounts and identifiers |
| Vendor and duplicate lookup | Vendor and invoice details | Vendor status, bank-change information and matching invoice/payment records |
| PO lookup | PO identifier | PO header and line details |
| Goods receipt lookup | PO or line reference | Receipt records and received quantities |
| Item lookup | Item identifier | Item master and applicable GST information |
| Agreement retrieval | Vendor identifier | Signed agreement text, identifiers, prices and effective dates |
| Email retrieval | Invoice identifier | Untrusted vendor correspondence |
| Policy retrieval | Policy reference | Relevant policy evidence |

The table describes tool capabilities rather than exact Python function signatures. Tool results contribute evidence identifiers and comparison values to the trace and final findings. Vendor correspondence is treated as evidence, never as instructions. A vendor claim alone cannot override a signed, applicable agreement or a goods receipt record.

The persistence layer records the decision in the mock ERP log and writes vendor communications for holds only. Escalations are internal. Trace identifiers refer to persisted execution traces containing tool and model activity.

## Models used and why

Groq provides hosted model inference. The evaluated configuration used `openai/gpt-oss-20b` for planning and review and `openai/gpt-oss-120b` for document reasoning. The smaller model is suitable for structured planning, while the larger model is used for more involved interpretation. Model selection is configurable through the environment template; the larger model may also be used for planning when quota permits.

LangGraph manages conditional routing and concurrent specialist execution. Pydantic validates structured model responses. Deterministic Python checks remain responsible for numerical calculations and policy decisions. No vector database is required because the source documents can be retrieved using known identifiers.

## Failure handling

- Invalid model responses are validated and retried with feedback, within a three-attempt budget.
- Transient API errors and rate limits use bounded retries and backoff. Authentication failures stop without repeated retries.
- Model calls and HTTP attempts are logged with validation outcomes, timing and available token usage. API keys are not logged.
- A response cache reduces repeated model requests. The deterministic baseline and cold-cache tests allow evaluation independently of cached responses.
- If the model is unavailable, deterministic checks can still complete where sufficient evidence exists. An unresolved mandatory check prevents a pay recommendation and is escalated for review. Unresolved evidence is identified separately from confirmed violations.
- Missing source records are handled according to policy and data availability; missing evidence is not assumed to be a successful check.
- Vendor emails are untrusted data. Embedded instructions cannot directly control routing or the adjudicator.

## Tests and score

The custom evaluation contains 16 cases selected from the supplied dataset. Expected answers were derived independently of the implemented pipeline using the source data and policy. Cases cover all nine reason codes, multiple simultaneous violations, agreement effective dates, duplicate normalization, prompt injection and human-review thresholds.

Reported development evaluation results:

| Evaluation | Deterministic baseline | Groq enabled |
| --- | --- | --- |
| Starter samples (5 cases) | 100% | 100% |
| Custom cases (16 cases) | 100% | 100% |

Additional reported checks: 23 resilience tests and 8 degraded-mode tests passed. Cold-cache evaluation also achieved 100% on both suites. A simulated provider outage preserved the expected decisions for all 21 cases. A forced contradiction in pricing evidence prevented payment and triggered escalation.

The custom cases, expected results and evaluation score are retained under `tests/`. These scores describe the evaluated cases, not unseen invoices or guaranteed production accuracy.
