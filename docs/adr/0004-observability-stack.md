# ADR-0004: Observability stack

- ID: ADR-0004
- Status: Accepted
- Date: 2026-12-03
- Accepted by / on: sagar rana / 2026-12-03 (D-0017)
- Related specs: none yet
- Supersedes / Superseded by: -

## Context
Owner chose Langfuse, Prometheus, Grafana, OpenTelemetry, cAdvisor, Loki, custom security logs; Sentry dropped for now (D-0016). Dev target 8 GB (D-0013).

## Problem
Full visibility without making local development unusable.

## Decision
App emits OTel traces, Prometheus metrics, structured JSON logs (incl. security events) and Langfuse LLM traces. Langfuse runs in Compose profile `observability`; Prometheus, Grafana, Loki, cAdvisor, OTel collector in profile `monitoring`. Core stack runs without either; instrumentation no-ops when backends are absent.

## Alternatives considered
- Always-on full stack: exceeds 8 GB.
- Managed SaaS: data leaves machine; not chosen.

## Consequences
- Two optional profiles to maintain; dashboards provisioned as code.
