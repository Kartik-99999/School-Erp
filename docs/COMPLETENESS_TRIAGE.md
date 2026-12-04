# Product Completeness Triage (G21)

Static audit of 2026-12-04: every web API call (164) and mobile API call
(59) was cross-checked against the 236 backend routes; the UI was scanned
for stub handlers, dead links, and fictional data.

## Verified clean (no action)

- **API wiring:** all web + mobile calls resolve to real routes (5 apparent
  misses were query-template artifacts in the checker, each verified at
  its source file).
- **Stubs:** zero TODO/FIXME/empty handlers; zero backend
  `NotImplementedError`; no `<a href="#">` dead links.

## Fixed in this pass

- **Student notices feed** (`frontend/src/app/student/notices/page.tsx`):
  removed the dead Filter button (tag slider already filters) and the fake
  like/comment/share row (hardcoded zeros, no backend); categories now map
  the real `Notice | Circular` field; attachments are working download
  links instead of dead rows; tag list trimmed to what the API serves.
- **Student dashboard** (`frontend/src/app/student/dashboard/page.tsx`):
  was ~90% fictional (hardcoded GPA 3.8, 96% attendance, fake deadlines
  and notices, `[].map` schedule, two dead buttons). Now wired to real
  APIs: pending-homework count, attendance %, average score across
  published results, today's timetable slots with live active status,
  top-2 real deadlines, 2 latest real notices; dead buttons are real
  links; honest empty states everywhere.
- **Homework submission** (`frontend/.../homework/page.tsx` +
  `backend/.../academics.py`): the client sent a mock
  `dummy-uploaded-file-url/...` string that the API dutifully stored —
  submissions "succeeded" with no file. The endpoint now accepts a real
  validated private upload (or an explicit link URL) and rejects empty
  submits; the client sends the actual file. Covered by
  `test_homework_file_submit_stores_real_upload`.

## Deferred to G12 (polish, not breakage)

- `alert()` is the app-wide feedback mechanism (~30 sites); works but
  crude — replace with toasts/inline states during the frontend pass.
- Notices `images: []` grid code never renders (no gallery API wired to
  this feed); invisible, no user impact.
