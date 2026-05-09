# Scheduler — Documentation Index

This folder contains the canonical documentation for the Scheduler project.

Core docs:

- [Architecture and Guarantees](architecture.md)
- [API Reference (detailed)](api.md)
- [API Endpoints (summary)](api_endpoints.md)
- [Job State Machine](state-machine.md)
- [Idempotency Guide](idempotency.md)
- [Database Schema and Indexes](database.md)
- [Operations and Runbook](operations.md)

Developer docs:

- [Developer setup and running tests](development.md)

Quick links:

- Health check: `GET /health`
- Metrics: `GET /metrics`

Run locally / Local API docs:

- Start the local server:
	`uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload`
- Open the API docs in your browser at: http://localhost:8000/docs
- Open the alternate docs view at: http://localhost:8000/redoc

If you are contributing, start with [development.md](development.md) to set up your environment.
