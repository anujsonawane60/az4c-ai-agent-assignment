# System architecture

The invoice exception desk combines conditional multi-agent orchestration with deterministic financial policy checks.

```mermaid
flowchart TD
    A[CLI: run or eval] --> B[Ingest and evidence probe]
    B --> C[LLM orchestrator: agent selection and depth]
    C --> D[Coverage guard: validate and clamp plan]
    D -->|Conditional concurrent execution| R[Risk and Fraud]
    D -->|Conditional concurrent execution| P[PO and Delivery]
    D -->|When price comparison is applicable| V[Pricing]
    D -->|Conditional concurrent execution| T[Tax Verification]
    B -.-> U[Read-only tool layer]
    R -.-> U
    P -.-> U
    V -.-> U
    T -.-> U
    U --> DB[(SQLite source data)]
    U --> DOC[Policy, agreements and vendor emails]
    C -.-> M[Groq model layer]
    R -.->|Deep review| M
    P -.->|Deep review| M
    V -.->|Document reasoning| M
    T -.->|Deep review| M
    M --> S[Structured validation, retries and cache]
    S -.-> L[Execution trace]
    U -.-> L
    R --> J[Deterministic adjudicator]
    P --> J
    V --> J
    T --> J
    J --> O[Decision, reasons, evidence, needs_human]
    O --> W[Persistence]
    W --> ERP[Mock ERP status]
    W -->|Hold only| EMAIL[Vendor outbox]
    W --> L
    W --> F[Result JSON or evaluation score]
```

## Execution flow

1. Ingest the case and probe evidence availability through tools.
2. Request a structured plan and enforce minimum check coverage and investigation depth.
3. Run selected specialist agents concurrently. Deep reviews are conditional; deterministic checks remain mandatory wherever applicable.
4. Collect findings and evidence. Apply policy precedence and human-review thresholds without an LLM. Unresolved mandatory checks prevent payment.
5. Persist the decision and trace. Produce a vendor communication only for a hold.

## Design boundaries

The planner selects agents and depth, not their execution order. Specialist reviews are advisory except where pricing evidence can establish an unresolved contradiction. Vendor text is untrusted and cannot override policy. The deterministic baseline is available for regression testing and degraded operation.
