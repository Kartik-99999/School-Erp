# ERPCore Authorization Matrix

Every API route is tenant-bounded by strict RLS (see `backend/enable_rls.py`).
On top of that, each endpoint group enforces one of:

- **Gate** — `require_roles([...])`: caller must hold one of the roles (else 403).
- **Scope** — the query is filtered to the caller's own objects
  (`deps.resolve_own_student_ids`: Student → self, Parent → children;
  staff → tenant-wide).
- **Own** — single-object ownership check (IDOR guard).

Roles: SA = School Admin, Sup = Super Admin, T = Teacher, A = Accountant,
P = Parent, S = Student. A blank cell means no access (403/404/empty).

## Students & families

| Endpoint group | SA | Sup | T | A | P | S | Mechanism |
|---|---|---|---|---|---|---|---|
| `GET /students`, `GET /students/paged` | all | — | all | all | children | self | Scope |
| `GET /students/me` | own* | own* | own* | own* | own* | own | Own (by user_id; 404 if no student row) |
| `GET /students/{id}`, `/documents`, `/certificates/{type}` | any | any | any | 403 | child only | self only | Own (`_authorize_student_access`) |
| `POST /students`, `PUT /students/{id}`, promote, bulk import | yes | — | | | | | Gate SA/Sup |
| `POST /students/{id}/documents`, `DELETE .../documents/{doc}` | yes | — | | | | | Gate SA/Sup |
| `GET /student-portal/*`, `POST /student-portal/leaves` | | | | | child† | self | Gate S/P + Own (`_resolve_student`) |
| `GET /messages/me`, `POST /messages/me` | | | | | own | | Gate Parent |
| `GET/POST /messages/threads*` | yes | — | | | | | Gate admins |

\* Any role may call `/me`; it resolves by the caller's own user_id.
† Parent must pass `student_id` of their own child.

## Staff & payroll

| Endpoint group | SA | Sup | T | A | P | S | Mechanism |
|---|---|---|---|---|---|---|---|
| `GET /staff`, `GET /staff/{id}` | full | — | trimmed‡ | full | 403 | 403 | Gate staff + field trim |
| `GET /staff/attendance/daily`, `POST /staff/...` | yes | — | mark§ | | | | Gate |
| `GET/POST /payroll/*` (structures, payslips, process) | yes | — | | yes | | | Gate SA/Sup/A |
| `GET /leaves/applications/me`, `POST /leaves/apply` | own | own | own | own | | | Gate staff + Own staff row |
| `GET /leaves/applications`, student leaves, status updates | yes | — | | | | | Gate SA/Sup |

‡ Teachers see names/designations/departments only (bank, phone, address, DOB nulled).
§ Teachers may mark staff attendance for the current day only.

## Academics

| Endpoint group | SA | Sup | T | A | P | S | Mechanism |
|---|---|---|---|---|---|---|---|
| Periods/timetable/syllabus/homework **reads** | all | — | all | all | all | all | Tenant-wide (class-visible content) |
| `GET /academics/timetable/teacher/{id}` | any | any | own | 403 | 403 | 403 | Own |
| Periods/timetable/homework/syllabus **writes** | yes | — | yes | | | | Gate SA/Sup/T |
| Homework submit | yes | — | | | | yes | Gate S/SA/Sup |
| `GET /exams/*` catalogs, schedules | all | — | all | all | all | all | Tenant-wide |
| Marks entry/results processing `GET /exams/results` | yes | — | yes | | | | Gate SA/Sup/T |
| `GET /exams/student/me/results` | | | | | | own | Own |
| Classes/sections/subjects reads | all | — | all | all | all | all | Tenant-wide |
| Classes/sections/subjects writes | yes | — | | | | | Gate SA/Sup |

## Attendance

| Endpoint group | SA | Sup | T | A | P | S | Mechanism |
|---|---|---|---|---|---|---|---|
| `GET /attendance/students/daily|threshold|register/pdf` | yes | — | yes | 403 | 403 | 403 | Gate SA/Sup/T |
| `POST /attendance/students/bulk` | any date | — | today only | | | | Gate + date rule |
| `POST /attendance/staff/bulk` | any date | — | today only | | | | Gate + date rule |
| `GET /student-portal/attendance` | | | | | child | self | Gate S/P + Own |

## Fees & payments

| Endpoint group | SA | Sup | T | A | P | S | Mechanism |
|---|---|---|---|---|---|---|---|
| `GET /fees/dues`, `GET /fees/receipts` | yes | — | 403 | yes | 403 | 403 | Gate finance/admin |
| `POST /fees/payments/offline` | yes | — | | yes | | | Gate SA/Sup/A |
| `POST /fees/payments/online/initiate` | yes | — | 403 | yes | child | self | Gate + Own |
| `GET /fees/receipts/{id}/pdf|html` | yes | — | yes | yes | child | self | Gate + Own |
| `GET /fees/types|heads|structures`, `GET /fees/payment-options` | all | — | all | all | all | all | Tenant-wide |
| Fee heads/structures writes | yes | — | | | | | Gate SA/Sup |
| `POST /fees/payments/online/webhook/{school}` | — | — | — | — | — | — | Per-school HMAC (public, G08) |

## Communication (audience-tagged)

Audiences: `All`, `Students`, `Parents`, `Staff`. Staff roles
(SA/Sup/A) read every audience; portals read `All` + their own
(Student→Students, Parent→Parents, Teacher→Staff).

| Endpoint group | SA | Sup | T | A | P | S | Mechanism |
|---|---|---|---|---|---|---|---|
| `GET /communication/notices|events|polls|galleries*` | all | all | All+Staff | all | All+Parents | All+Students | Role-derived audience |
| `POST /communication/notices` (create) | yes | — | yes | | | | Gate SA/Sup/T |
| `POST /communication/polls/{id}/vote` | yes | — | yes | yes | yes | yes | Audience check |
| Notice pin | yes | — | | | | | Gate SA/Sup |

## Library / transport / hostel / activities

| Endpoint group | SA | Sup | T | A | P | S | Mechanism |
|---|---|---|---|---|---|---|---|
| `GET /library/books`, vehicles/routes/stops, buildings/rooms | all | — | all | all | all | all | Catalogs (no PII) |
| `GET /library/issues` | all | — | all | all | children | self | Scope |
| Issue/return books | yes | — | | | | | Gate SA/Sup |
| `GET /transport/routes/{id}/students`, `/manifest/pdf` | all | — | all | all | children | self | Scope |
| Transport writes, student assignment | yes | — | | | | | Gate SA/Sup |
| `GET /hostel/allocations` | all | — | all | all | children | self | Scope |
| Hostel writes | yes | — | | | | | Gate SA/Sup |
| Houses/clubs/sports lists | all | — | all | all | all | all | Catalogs |
| `*/members` rosters | all | — | all | all | children | self | Scope |
| Houses/clubs/sports writes, membership changes, points | yes | — | | | | | Gate SA/Sup |
| `GET /activities/students/{id}`, `/me`, `/children` | any | any | any | any | children | self | Own |

## Platform (Super Admin)

All `/super-admin/*` endpoints require the Super Admin role AND set the
request-scoped RLS bypass (`get_super_admin_db`). Tenant endpoints 403 for
role-less/school-less tokens instead of running unscoped.

## Audit trail

| Endpoint group | SA | Sup | T | A | P | S | Mechanism |
|---|---|---|---|---|---|---|---|
| `GET /audit` | own school | 403* | 403 | 403 | 403 | 403 | Gate SA/Sup + tenant context |

\* The endpoint requires tenant context, which Super Admin tokens don't carry,
so platform admins currently get 403 here (documented limitation; cross-tenant
audit review is future work — the rows themselves are protected by strict RLS
and append-only grants).

## Auth, onboarding, account

Public (credential-verified, no JWT): login, refresh, logout,
forgot/reset-password(+confirm), 2FA verify, school signup, school lookup,
public enquiry, Razorpay webhook. Post-credential, every path scopes to the
resolved tenant (or verified-Super-Admin bypass) before touching tenant tables.

- `POST /auth/reset-password` — SA (own school only) / Sup.
- `POST /auth/change-password`, `/auth/2fa/*` management — any authenticated
  user, own account only (2FA disable additionally requires the password).
- `PUT /academic-years/active` — any authenticated user, own preference only.
- `GET /settings/me` — any tenant role (public school profile fields only;
  secrets are never in this schema). All other `/settings/*` — SA/Sup.

## Frontend routes (defense in depth, never the sole control)

`middleware.ts` requires authentication for `/super-admin|admin|teacher|
accountant|student|parent|dashboard/*` and matches each portal prefix to the
session role (`/admin/*` → School Admin, etc.; `/dashboard/*` admits any
authenticated role and role-branches inside). Every API above re-checks the
role server-side; the middleware only shapes navigation.

## Known limitations (documented, not silently open)

- Teachers read tenant-wide student/attendance/exam lists: the schema has no
  teacher↔class assignment to scope them to their own classes. Bank/PII
  fields are trimmed from staff directory reads for teachers. Scoping
  teachers to assigned classes needs a class-teacher mapping (future work).
- `GET /academics/homework?class_id=` is class-visible to any tenant role
  (assignment text, not PII).
- Super Admins cannot call tenant-context endpoints directly (403, no school
  claim) — they use `/super-admin/*` or tenant-scoped views; this is
  intentional (explicit bypass only through audited paths).
