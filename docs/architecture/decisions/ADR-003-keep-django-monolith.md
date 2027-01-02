# ADR-003: Keep Django Monolith Architecture

- **Status:** Accepted
- **Date:** 2026-12-31

## Context
ORM Workbench serves an HTML/CSS/Vanilla JS interface, Django ORM playground, documentation guide, contact form, and legal pages.

## Decision
Keep the single Django application monolith with thin views and dedicated service modules instead of migrating to React, FastAPI, or microservices.

## Consequences
- Zero additional build pipelines, lower operational complexity, simpler local onboarding, and full preservation of existing UI and features.
- Clean module boundaries (`sandbox/`, `services/`, `config/`) allow swapping the execution backend later without rewriting Django views.

