# Project brief: Ledger billing service

Ledger is an internal billing API. Four agents share one Plumbline graph:
a Researcher tracks the libraries we build on, an Analyst owns the design,
and two Engineers implement it. Every design claim must cite a source.

Requirements:

1. **Auth.** API-key auth with per-team rate limits.
2. **Routing.** REST endpoints; path parameters carry account and invoice ids.
3. **Storage.** PostgreSQL with versioned migrations.
4. **Delivery.** Docker image, CI on every merge, OpenAPI docs published.
5. **Quality.** Contract tests for the public API before release.
