# How I used AI coding tools

I used ChatGPT and Claude Code during this assignment.

## ChatGPT

I used ChatGPT to understand the assignment requirements, discuss the architecture, choose technologies, plan the implementation and review the progress reported by Claude Code. It helped me identify potential problems with dynamic routing, mandatory checks, failure handling and evaluation isolation.

## Claude Code

I used Claude Code to inspect the starter repository and database, analyse the AP policy, implement the Python rule engine and LangGraph workflow, integrate Groq models, prepare test cases, debug issues and run evaluations. It also helped with resilience testing and reviewing the implementation.

## My decisions and review

I chose to build the invoice exception desk with one orchestrator and four specialist agents: Risk and Fraud, PO and Delivery, Pricing, and Tax Verification. I wanted deterministic Python calculations and policy precedence, with LLMs used for planning and evidence interpretation rather than arithmetic.

I directed the development in stages and reviewed Claude Code's reported results before moving forward. I requested that applicable checks should not be skipped when another agent finds an exception, and that unresolved mandatory checks should prevent payment. I also requested separate evaluation outputs and incremental Git commits.

One important correction was the planner's execution order. The initial implementation described an ordered plan, but the review showed that LangGraph ran the selected agents concurrently. I requested verification of this behaviour, and Claude Code corrected the plan representation to reflect concurrent selection rather than claiming sequential execution.

I also requested tests for malformed model responses, API failures, retries and fresh-cache evaluation. Claude Code implemented and ran those checks and reported the results. The deterministic baseline was retained to detect regressions during model integration.

ChatGPT assisted with drafting this documentation. The implementation and testing were AI-assisted; I do not claim to have manually written every line or independently reproduced every reported test result.
