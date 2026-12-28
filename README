# Reconcile — Intelligent SSP-DSP Revenue Reconciliation Agent

## Overview

Reconcile is a hybrid AI-powered revenue reconciliation agent designed for the programmatic advertising industry. It automates report comparison, discrepancy detection, root-cause investigation and controlled financial resolution.

## Why Reconcile?

Traditional reconciliation relies heavily on spreadsheets, manual calculations and repeated communication between partners. Reconcile simplifies this process through automated analysis, structured investigations and evidence-based financial workflows.

## Key Features

- Automated SSP and DSP report reconciliation
- Revenue, impression and CPM discrepancy analysis
- Daily, monthly, partner and ad-format breakdowns
- Revenue discrepancy decomposition
- Automated anomaly detection
- AI-assisted root-cause investigation
- Evidence verification and policy-based recommendations
- Multi-partner reconciliation
- Financial approval and month-end closure
- Invoice reconciliation and audit history
- Downloadable reconciliation reports

## Try the Application

https://ssp-dsp-reconcile.trimosprey64.chatgpt.site

The browser-based version requires no installation and supports analytical reconciliation. The complete AI and financial workflows are available in the local Python application.

## Report Upload Requirements

Upload two CSV files: one SSP report and one DSP report.

Both reports should contain:

| Column | Example |
|---|---|
| Date | 2026-11-01 |
| Partner | DSP Alpha |
| Ad Format | Display |
| Impressions | 100000 |
| Revenue (USD) | 250.00 |

Use comparable reporting periods, currencies and metrics. The recommended date format is YYYY-MM-DD. Custom column mapping is available in the quick reconciliation interface.

## Technical Architecture

The agent combines deterministic reconciliation calculations with local AI-assisted investigation.

Data ingestion → Validation → Normalization → Reconciliation → Anomaly detection → AI investigation → Evidence verification → Human approval → Financial closure

## Technology Stack

- Python
- SQLite
- HTML, CSS and JavaScript
- Ollama
- Qwen 2.5 3B
- Pytest
- Git and GitHub

## AI Architecture

The local language model assists with discrepancy investigation, potential root causes and recommended next actions. Financial calculations and policy decisions are controlled by deterministic logic. AI cannot independently approve financial adjustments.

## Local Setup

Clone the repository:

    git clone https://github.com/jaychow05/ssp-reconciliation-agent.git
    cd ssp-reconciliation-agent

Create a Python virtual environment on Windows:

    python -m venv .venv
    .venv\Scripts\Activate.ps1
    python -m pip install -r requirements.txt

For optional local AI functionality, install Ollama and download the model:

    ollama pull qwen2.5:3b

Create a local .env file with:

    LLM_PROVIDER=ollama
    LLM_MODEL=qwen2.5:3b
    OLLAMA_HOST=http://localhost:11434

Dashboard launch command for an initialized synthetic workspace:

    python run_dashboard.py --synthetic --month 2026-11 --complete

Open http://127.0.0.1:8765/

Fresh-clone initialization is pending independent verification. Additional synthetic fixtures or initialization steps may be required.

## Testing

    python -m pytest -v

Use synthetic or anonymized data for testing.

## Target Users

- Ad Operations teams
- Programmatic advertising teams
- Revenue Assurance teams
- Finance and Billing teams
- SSP and DSP partner managers

## Security and Governance

The public analytical version processes reports in the browser. The local agent uses evidence verification, deterministic financial controls and human approval. The full application is currently an MVP and is not intended for unrestricted production deployment.

## Project Status

Functional MVP with browser-based analytical access and local AI-assisted workflows. Independent user acceptance testing and clean-install verification are pending.

## Future Enhancements

- Automated partner API integrations
- Scheduled reconciliation
- Automated discrepancy notifications
- Authenticated multi-user access
- Enterprise deployment
- Advanced portfolio analytics

## Project Vision

Transform revenue reconciliation from a manual reporting activity into an intelligent, scalable and evidence-driven business process.
