# English interface and built-in prompts

## Recovery points

- Original branch: `new_big_project`.
- Original checkpoint: `58971ac` (`chore: checkpoint research workspace before English migration`).
- English branch: `codex/english-ui-and-prompts`.

The checkpoint includes source, tests, and architecture documents. Local dependency
caches, credentials, Specialist runtime workspaces, and project data remain on disk
and are excluded from Git. No project outputs or conversations were migrated.

## Scope

- Application-owned labels, buttons, tooltips, placeholders, empty states,
  confirmation dialogs, errors, and prefilled Chat requests are English.
- This includes Workerspace/task cards, revisions/resume/history, Project Map,
  project files, Specialist management, Studio, and settings.
- Ant Design uses `en_US`; the document language is `en`.
- Backend status/error messages, model retry progress, plan-save receipts,
  capability checks, recovery hints, and generated result-summary templates are English.
- Built-in prompt prose and examples are English. Replies/plans/reports default to
  English unless the user explicitly requests another language.
- Names, filenames, paths, user-authored Profiles/Skills, project goals, existing
  reports, and saved chat/history are preserved verbatim. Old persisted Chinese
  task summaries may therefore remain visible; this is not a data translation.
- Chinese input aliases, scientific-evidence parsers, and historical receipt
  recognizers remain compatible. There is no translation-model request in the UI
  or prompt assembly path.

## Regression guards

Run from `front_archive`:

```sh
node tests/englishCopy.test.mjs
node tests/run-task-controls.mjs
npm run typecheck
npm run build
```

Run from the repository root:

```sh
python scripts/audit_english_copy.py
python -m pytest tests/test_english_copy.py
```

`scripts/english_input_exceptions.json` is a reviewed list of Chinese **input**
and legacy-data matching literals, not UI copy or prompt text. Do not blindly
regenerate this list to silence a newly introduced Chinese message. Comments and
docstrings that are not injected into a model are outside the language migration.

## Verification on 2026-09-27

- Frontend type checking, English copy audit, task-control rendering/state tests,
  and production Docker build passed.
- Backend English copy audit passed.
- Compared complete backend suites in separate clean temporary checkouts under
  the same Python runtime: original checkpoint had 1,199 tests, 78 failures,
  20 skips; the translated candidate had 1,200 tests, the **same 78 failures**,
  20 skips, and 1,102 passes. No additional failing test IDs were introduced.
- Existing failures include retired Notebook/legacy management tests and outdated
  service fakes. They were not hidden, skipped, or repaired as part of localization.
- Two additional focused regression tests cover English status output and
  English/Chinese gene-evidence compatibility.
- The final focused backend suite passed all 142 tests, covering copy guards,
  planning receipts/recovery, chat progress, planning, agent loops, result
  summaries, task contracts, and continuation.
- Browser verification is read-only: no analysis task, package installation,
  file mutation, or paid model request is initiated to test text.
- Read-only browser checks covered Workerspace, task cards, Team, Project Map,
  the project file tree, settings/model selection, Specialist management, and
  Task Studio. Application labels are English; saved user text remains intact.
- Deployed the production frontend and restarted backend/runner after checking
  that no analysis jobs or chat runs were active. All three services are healthy;
  frontend and backend health endpoints returned HTTP 200. The final browser
  check showed the English Workerspace with no captured console errors.

## Historical task summaries

Historical Chinese task summaries now have reviewed English display copies in
each project's `.biolab/localization/task_summaries.en.json`. The catalog stores
the original text, its SHA-256 identity, the English translation, and preserved
names. Original task/session records, Observer events, conversations, task plans,
and scientific artifacts remain unchanged. REST responses, Project Flow updates,
and Observer snapshots use the same display catalog; no model call is made during
page loading or polling. Unknown or subsequently changed text is never guessed.

`scripts/localize_historical_task_summaries.py` inventories existing summary
fields and installs a fully reviewed catalog only after checking coverage, inline
paths/identifiers, and numeric values. Catalog backups are kept under
`.biolab/localization/backups/`. Translation catalogs are private project data,
not source files committed to Git. Removing a project's catalog restores the
original display without changing any execution record.

The initial historical conversion covers 70 unique Chinese summaries (60 in
Bladder_scRNA and 11 in an existing smoke-test project, with one shared text).
All entries passed coverage/path/numeric checks. Twenty focused tests passed,
including source-record immutability, cache invalidation, response scoping, and
missing/changed translation rejection. The live T002 Action API returns its full
English summary while its original Chinese execution receipt remains unchanged.

## Rollback

After saving any later work, switch back to `new_big_project`, rebuild/recreate
the frontend, and restart backend/runner only when no tasks or chat runs are
active. Application source rolls back; user data and existing task results stay
unchanged. Neither branch has been pushed by this migration.
