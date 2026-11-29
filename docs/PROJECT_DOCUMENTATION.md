.# CivicResolve AI — BTech Capstone Project

**Project type:** civic issue management web application prototype  
**Implementation:** React + Vite, FastAPI, SQLAlchemy, SQLite, Gemini API, Leaflet and Recharts  
**Environment:** Local demonstration using fictional seed data

> **Implementation status (updated 26 Nov 2026):** Demo provisioning is opt-in (`CIVIC_DEMO_MODE=true`). New routing suggestions require imported GeoJSON and remain advisory until an authorized human assigns the report. Imported datasets start inactive and require an admin source-verification attestation. Voice and translation are configurable adapters, not bundled providers. See the root README for current setup and deployment limits; older descriptions below that conflict with it are superseded.

## 1. Abstract

CivicResolve AI is a centralized prototype for receiving local civic complaints and coordinating their review. Citizens submit a description, category, address, optional coordinates, optional image, and optional voice input. A centralized AI pipeline produces advisory classification, photo observations, priority cues, summaries and duplicate candidates. When an administrator imports and attests a verified jurisdiction dataset, point-in-polygon matching can suggest a department; assignment remains a human decision. Authorities manage the report lifecycle, field workers attach completion evidence, and citizens confirm or reject a resolution. Every workflow update is persisted as status history. The application includes fictional sample SLA escalation, in-app notifications, role-scoped dashboards and database-backed analytics.

## 2. Problem statement

Civic issues are often reported through fragmented channels. A citizen may not know which department owns a problem or how to follow its progress, while authorities may lack a shared queue and an auditable history. This prototype demonstrates a shared report record, role-based handling, transparent status updates, evidence and operational summaries.

## 3. Objectives

- Provide citizens with a consistent complaint submission and tracking flow.
- Route reports to configured departments while retaining human authority over official decisions.
- Keep assignment, evidence, resolution, feedback and escalation history.
- Demonstrate centralized AI assistance with a deterministic offline fallback.
- Provide sample SLA monitoring, in-app notifications and performance analytics.
- Use a modular frontend/backend structure that can be extended beyond the local prototype.

## 4. Existing system and limitations

The existing-system scenario is fragmented phone, paper, email and messaging intake. It can make ownership, follow-up and reporting difficult. CivicResolve demonstrates a single record and shared workflow, but does not integrate with real government systems, identity providers, verified municipal boundaries, official policy corpora, SMS/email providers or a production case-management platform.

## 5. Proposed system

The React client calls a role-protected FastAPI API. SQLAlchemy persists accounts, departments, reports, assignments, images, voice references, jurisdiction decisions, status history, feedback, audit events, notifications, SLA rules and AI metadata. Local development uses SQLite; a SQLAlchemy URL and private S3-compatible storage adapter exist for configured deployment, but deployment and recovery are not verified. Outbound AI, speech and translation calls require explicit opt-in. Provider failures use a local fallback or manual-review state. Authorities and citizens retain control of assignment, rejection and resolution confirmation.

## 6. Functional requirements

1. Citizens register, log in, submit reports and view only their own reports.
2. Reports accept an issue category, description, address, optional coordinate pair and optional JPG/PNG/WebP evidence image.
3. The AI pipeline records classification, image assessment, priority, route, duplicate candidates, summary, model mode and processing state.
4. Authorities access only their department queue, assign field staff, update permitted statuses, add internal remarks and review completion evidence.
5. Field staff access only assigned complaints and upload completion evidence.
6. Citizens receive stored in-app notifications, submit feedback, confirm a resolved complaint or reopen it with a reason.
7. Admins manage users, departments, deterministic routing rules and demonstration SLA rules; view audit events and analytics.
8. The backend scanner detects overdue work and persists escalation history, status history and notifications to the citizen and senior authority.
9. The application supports authenticated image retrieval and role/assignment authorization.

## 7. Non-functional requirements

- **Security:** salted scrypt password hashes, expiring JWTs, role checks, department/assignment scoping, bounded image uploads and private image retrieval.
- **Validation:** FastAPI/Pydantic input validation, category and status checks, coordinate bounds, rejection reasons and duplicate review state validation.
- **Availability:** complaint intake remains functional without Gemini through local fallback.
- **Auditability:** status history stores actor and timestamp; administrative and AI activity is recorded where implemented.
- **Usability:** responsive React layouts, loading and error feedback, clear sample-data labels and advisory AI language.
- **Maintainability:** feature modules for the AI pipeline and separate frontend components within the existing React application.
- **Privacy:** no provider secret is returned from API status routes; photo access requires authentication and scope authorization.

## 8. System architecture

```mermaid
flowchart LR
  C[Citizen / Authority / Field staff / Admin] --> UI[React + Vite UI]
  UI --> API[FastAPI REST API]
  API --> AUTH[JWT + role and scope checks]
  API --> DB[(SQLAlchemy / SQLite)]
  API --> FILES[Private local image storage]
  API --> AI[Central AI orchestrator]
  AI --> GEM[Gemini structured output]
  AI --> FALLBACK[Local fallback analysis]
  AI --> RULES[Priority, routing and duplicate rules]
  API --> SLA[Backend SLA scanner]
  SLA --> DB
  API --> MAP[Leaflet + OpenStreetMap]
  UI --> CHARTS[Recharts analytics]
```

The request/response API is synchronous. AI complaint processing uses FastAPI background tasks and the SLA scanner runs in the API process for this prototype. Those jobs are not durable across process failure; replace them with a persistent worker or queue before production use.

## 9. Use-case diagram

```mermaid
flowchart LR
  Citizen((Citizen))
  Authority((Department authority))
  Field((Field staff))
  Admin((Platform admin))
  Report[Submit and track complaint]
  Verify[Confirm or reject resolution]
  Assign[Assign report and field staff]
  Evidence[Upload completion evidence]
  Status[Update complaint status]
  Configure[Manage users, routing and sample SLAs]
  Analytics[Review analytics and escalations]
  Citizen --> Report
  Citizen --> Verify
  Authority --> Assign
  Authority --> Status
  Authority --> Evidence
  Field --> Evidence
  Admin --> Configure
  Admin --> Analytics
  Authority --> Analytics
```

## 10. DFD Level 0

```mermaid
flowchart LR
  Citizen[Citizen] -->|Report, image, feedback| System((CivicResolve AI))
  System -->|Status, notifications, resolution| Citizen
  Authority[Authority] -->|Assignment, status, remarks| System
  System -->|Department queue, escalation| Authority
  Field[Field staff] -->|Completion evidence| System
  Admin[Administrator] -->|Configuration and review| System
  System -->|Analytics, audit and SLA view| Admin
  System <--> DB[(CivicResolve database)]
  System <--> Gemini[Gemini API, optional]
```

## 11. DFD Level 1

```mermaid
flowchart TD
  Intake[1. Validate citizen report] --> Store[(D1 Complaint and image store)]
  Store --> Process[2. Run AI intake and local fallback]
  Process <--> Gemini[Gemini API, optional]
  Process --> Rule[3. Apply deterministic priority and routing rules]
  Rule --> Store
  Rule --> Notify[4. Create citizen and department notifications]
  Store --> Authority[5. Authority assigns and updates work]
  Authority --> Field[6. Field staff attaches evidence]
  Field --> Store
  Store --> Citizen[7. Citizen verifies or reopens]
  Citizen --> Store
  Store --> SLA[8. Backend SLA scanner]
  SLA --> Escalate[Escalation history and notifications]
  Escalate --> Store
  Store --> Analytics[9. Admin analytics and audit view]
```

## 12. Entity relationship model

```mermaid
erDiagram
  DEPARTMENT ||--o{ USER : employs
  USER ||--o| FIELD_STAFF : has
  DEPARTMENT ||--o{ FIELD_STAFF : assigns
  USER ||--o{ COMPLAINT : submits
  DEPARTMENT ||--o{ COMPLAINT : owns
  FIELD_STAFF ||--o{ COMPLAINT : assigned_to
  COMPLAINT ||--o{ COMPLAINT_IMAGE : contains
  COMPLAINT ||--o{ COMPLAINT_STATUS_HISTORY : records
  USER ||--o{ COMPLAINT_STATUS_HISTORY : changes
  COMPLAINT ||--o{ ASSIGNMENT : receives
  COMPLAINT ||--o| CITIZEN_FEEDBACK : receives
  USER ||--o{ AUDIT_LOG : acts
  COMPLAINT ||--o{ COMPLAINT_REMARK : has
  COMPLAINT ||--o| AI_PROCESSING_RESULT : analyzes
  COMPLAINT ||--o{ DUPLICATE_CANDIDATE : matches
  COMPLAINT ||--o{ NOTIFICATION : triggers
  USER ||--o{ NOTIFICATION : receives
  COMPLAINT ||--o{ ESCALATION_HISTORY : escalates
  DEPARTMENT ||--o{ ROUTING_RULE : configured_for
```

## 13. AI pipeline explanation

1. The API stores the report and evidence, records the citizen submission, and creates an AI processing row.
2. The orchestrator claims the row and records `AI Processing` in status history.
3. When configured, the centralized Gemini client sends a schema-constrained multimodal request and validates the response with Pydantic. Transient provider errors receive bounded retries; an image failure can fall back to text-only analysis.
4. A deterministic safety ruleset can raise priority to Critical for listed hazard phrases. Other model priority suggestions remain advisory.
5. Jurisdiction suggestions use the latest active, admin-attested GeoJSON dataset. Missing coordinates, absent data, outside points and overlaps enter manual review. AI category/dept suggestions never directly control assignment.
6. Duplicate candidates combine category, text/vector similarity and available location/address similarity. A human authority or admin confirms or dismisses candidates.
7. The result and metadata are stored. Provider absence or failure runs local fallback and keeps complaint intake available.
8. Authorities make official status and assignment decisions. No AI step closes a complaint.

## 14. Database schema summary

| Table | Purpose |
| --- | --- |
| `users` | Citizen, authority, field staff, admin and system accounts; department and senior-authority flag |
| `departments` | Department identity and description |
| `field_staff` | Field worker profile and department/zone |
| `complaints` | Report text, category, priority, status, coordinates, owner, department, staff, SLA due time |
| `complaint_images` | Private evidence and completion image references |
| `complaint_status_history` | Every transition, previous/next state, actor, reason and time |
| `assignments` | Department/staff assignment history and active flag |
| `citizen_feedback` | Citizen rating and comments |
| `audit_logs` | Administrative and system activity |
| `complaint_remarks` | Internal authority/admin notes |
| `routing_rules` | Configured category, subcategory and jurisdiction routing rules |
| `ai_processing_results` | Processing state, model mode, result JSON, safe error code and timestamps |
| `complaint_embeddings` | Local vector representation used for matching |
| `duplicate_candidates` | Candidate pair, similarity, evidence factors and review state |
| `knowledge_chunks` | Local assistant guidance and retrieval embeddings |
| `sla_rules` | Configurable sample hour targets by priority |
| `notifications` | Per-user message and read state |
| `escalation_history` | Escalation event, reason, priority, senior assignee and time |

The prototype uses SQLAlchemy `create_all` plus tracked additive compatibility steps. It does not yet use Alembic or a production migration framework.

## 15. API documentation

Interactive OpenAPI documentation is served at `/docs`; JSON schema is `/openapi.json`.

| Route group | Representative operations | Access |
| --- | --- | --- |
| `/api/auth` | Register, login, current user | Public login/register; authenticated profile |
| `/api/complaints` | List, create, detail, status, assign, reopen, feedback, resolution decision, remarks, completion photo | Citizen/authority/admin/assigned staff per operation |
| `/api/notifications` | List, mark one read, mark all read | Authenticated; rows are user-scoped |
| `/api/ai` | Status, result, process retry, assistant, routing rules, duplicate review, AI overview | Authenticated, with admin/authority restrictions |
| `/api/admin` | Overview, analytics, users, audit, SLA rules, departments | Admin |
| `/api/department` and `/api/staff` | Department summary and simulated field staff list | Admin or relevant authority |
| `/api/meta`, `/api/health` | Categories/departments/statuses and health | Public metadata and health |

## 16. Testing methodology and results

Backend tests use FastAPI `TestClient` with an isolated SQLite database path selected before app import. Current coverage includes authentication and role boundaries, seeded demo scale, notification privacy/read state, assigned staff evidence upload, invalid status transitions, configured SLA escalation, complaint image intake, AI fallback and structured-output validation, duplicate candidate review, citizen resolution confirmation, GeoJSON validation/import and activation, boundary matching edge cases, provider failure/manual fallback, transcript preservation and hazard negation checks.

Latest local verification is reported in the current root README/task report; provider integration tests use mocks and do not establish model quality. Frontend behavior is production-build checked but does not yet have browser automation coverage.

## 17. Future scope

- Move AI work and SLA scanning to a durable queue/worker with retries, idempotent claims and multi-process coordination.
- Adopt Alembic migrations, managed relational storage and private object storage with backup/retention policy.
- Integrate verified ward/municipality boundaries and geocoding, preserving the address-only fallback.
- Add approved SMS/email/push delivery, delivery logs and notification preferences.
- Add accessible browser-based end-to-end and frontend component tests.
- Improve duplicate clustering with human review feedback, spatial indexing and merge/supersede policy.
- Add privacy notices, consent, data retention controls, security review and operational observability.
- Replace sample SLA values and sample assistant content with approved government service rules after verification.

## 18. Conclusion

CivicResolve AI demonstrates an end-to-end civic complaint workflow with role-scoped processing, auditable status history, centralized advisory AI, field completion evidence, citizen resolution decisions, notifications, sample SLA escalation and operational analytics. It is suitable for a college demonstration. Real government use requires durable background jobs, verified jurisdiction and policy data, production security, privacy governance, managed storage and formal deployment operations.
