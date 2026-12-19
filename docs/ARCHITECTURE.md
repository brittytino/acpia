# ACPIA architecture

A short map of how the system is put together and why. Each decision below points at the code that implements it, so you can check the claim rather than trust it. The long-form design is in [ACPIA_MASTER_SPECIFICATION.md](../ACPIA_MASTER_SPECIFICATION.md).

## The one idea

> AI never becomes the evidence. AI produces intelligence *about* the evidence.

Evidence is stored once, fingerprinted, and recorded in an append-only ledger. Everything AI produces is recomputable, labelled as a proposal, and enters the case record only after an investigator confirms it.

## System map

```mermaid
flowchart LR
    citizen([Citizen]) --> seal["SEAL portal (Next.js)<br/>SHA-256 computed in the browser"]
    seal -- "hash, size, type, account<br/>(never the file body for illegal material)" --> api
    officer([Investigator]) --> console["Police console (Next.js)"]
    console <-- "REST + WebSocket" --> api

    subgraph backend [FastAPI backend]
        api[API v1] --> pipeline["Analysis pipeline<br/>(asyncio tasks)"]
        pipeline --> agents["Agents: artifact, narrative, link,<br/>authenticity, contradiction"]
        api --> custody["Custody ledger<br/>(hash chain)"]
    end

    agents -. "text/vision" .-> openrouter[(OpenRouter models)]
    agents -. "embeddings" .-> gemini[(Gemini embeddings)]
    api --> pg[("PostgreSQL + pgvector<br/>evidence, leads, graph, custody_log")]
    custody --> pg
    api --> files[(Evidence file storage)]
```

Two applications, one backend: the public SEAL portal can preserve and escalate but cannot analyse anyone; the console is where analysis happens.

## Decisions

### ADR-1: Tamper-evident custody ledger, enforced by the database

**Context.** Chain of custody is only worth something if nobody, including the operators, can quietly change history.

**Decision.** Every case event is an entry in `custody_log`. Each entry stores the previous entry's hash and its own SHA-256 over a canonical JSON payload (sorted keys, fixed separators). The runtime database role has `UPDATE`, `DELETE` and `TRUNCATE` revoked on that table. Migrations run as a different, table-owning role.

**Why.** The hash chain makes edits, deletions and reordering detectable. The revoke makes them hard to do in the first place, and it holds even if application code has a bug.

**Consequences.**
- Writers take a per-case Postgres advisory lock, otherwise two concurrent writers fork the chain and verification reports a false tamper alarm.
- A chain cannot show that the *latest* entries were removed. Anchor the head hash somewhere else (the sealed certificate) to cover that. Pinned by a test.

Code: `backend/app/core/custody.py`, `backend/app/database.py`. Tests: `backend/tests/test_custody_chain.py`.

### ADR-2: Hash in the browser, send the fingerprint

**Context.** Handling illegal material is a legal risk for a public portal, and citizens should not have to hand it over to report it.

**Decision.** SEAL computes SHA-256 with the Web Crypto API on the citizen's device. For material that is itself illegal, the server receives the hash, size, MIME type and the person's account, not the file.

**Why.** It is the strongest privacy position and the cleanest legal one, and the network tab shows it.

**Consequences.** The server cannot verify content it never received; it can only match the fingerprint later against the file an investigator acquires.

Code: `seal/lib/seal.ts`.

### ADR-3: A human gate on every AI finding

**Context.** AI output can be wrong, and a wrong finding in a case file does real harm.

**Decision.** Analysis creates leads with status `proposed`. Only one authenticated endpoint can change a lead to `confirmed` or `rejected`, and it records who judged it and writes a custody entry. Reports and certificates render confirmed findings only. A database check constraint ties status to the judge: a lead is `proposed` exactly when `judged_by` is empty.

**Why.** It makes "a person decided" a structural property rather than a policy.

**Consequences.** The constraint guarantees a judged lead has a judge, not that the judge is human. The real guarantee is that the confirm endpoint is the only writer, so review any new code path that touches lead status.

Code: `backend/app/api/v1/leads.py`, `backend/app/models/lead.py`.

### ADR-4: One Python service with in-process async work, not a fleet

**Context.** The first design had many services (a queue, an object store, an identity server, a graph database).

**Decision.** FastAPI with `asyncio` background tasks and a WebSocket for live updates. PostgreSQL with pgvector holds relational data, the graph (as node and edge tables) and embeddings. Auth is a short JWT module.

**Why.** Fewer moving parts to deploy, secure and explain. Work is dominated by model inference, not queue throughput.

**Consequences.** Background tasks die with the process and the in-memory rate limiter is per worker. Moving to several workers means a shared queue and a shared limiter store (Redis).

Code: `backend/app/pipeline.py`, `backend/app/api/v1/stream.py`, `backend/app/core/ratelimit.py`.

### ADR-5: Refuse to start in production with unsafe configuration

**Decision.** In production, startup fails loudly if secrets are still the development defaults, URLs point at localhost, or required keys are missing.

**Why.** A silently misconfigured deployment (open CORS, forgeable tokens, emailed links that point nowhere) is worse than one that does not start.

Code: `backend/app/config.py`. Tests: `backend/tests/test_small_modules.py`.

## Known gaps

- `SEED_DEMO_USERS` defaults to `true` and creates well-known demo accounts. The production guard does not currently check it. Disable it for any deployment holding real cases.
- The specification describes local models (Ollama) and filesystem storage; the current configuration uses OpenRouter, Gemini embeddings and Cloudinary. This document describes the code as it is.
- No end-to-end test yet covers the full report-to-certificate flow against a real database.
