# Repository Analysis

Static audit of the current source tree, focused on correctness, security boundaries, and performance on low end machines. No application code was changed and I did not run the test suite.

## Findings

### 1. Build pipeline invokes source files that are absent from this repository

**Severity: Critical — normal build and scrape flows fail before doing useful work.**

[`src/pipeline/builder.py`](src/pipeline/builder.py) constructs subprocess paths to `src/scraper.py` (line 135), `src/update_sheet.py` (149), `src/profile_summary.py` (153, 187), and `src/design.py` (228). The checked-in files instead live under `src/pipeline/` (`scraper.py`, `sheets.py`, `summary.py`, `design.py`); none of the four paths used by the builder exist. Python exits with a file-not-found error on the first scraper invocation, and the standalone design / summary / sheet subprocesses have the same mismatch. `main.py` already dispatches the actual module paths, so the source layout and subprocess command construction disagree.

**Recommendation:** Build subprocess commands from the actual module locations (or invoke `python -m src.pipeline.scraper`, etc.) and make path resolution work in both source and frozen builds. Add a smoke test asserting every subprocess target exists in the distribution layout.

### 2. The dashboard's password prompt is not an authorization boundary

**Severity: Critical if users rely on the prompt to protect team data or destructive actions.**

[`web/script.js`](web/script.js) ships the user names and password SHA-256 hashes to every browser (lines 1–12), validates passwords entirely client-side (3320–3349), and treats a browser-controlled `sessionStorage` value as authentication (16–19). The API in [`src/server/app.py`](src/server/app.py) has no corresponding login/session check; the `X-Studio: 1` header is a constant included in client code. Anyone who can reach the server can call lead, credential, file, and destructive endpoints directly without passing the UI gate. The README correctly says the server is unauthenticated and local-only, but the login overlay can still give users a false sense that it protects the API.

**Recommendation:** Either remove the password gate and label the app explicitly as local-only, or enforce authentication on the server for every sensitive endpoint using a real server-validated session. Do not treat a static client secret or custom header as authentication.

### 3. Recording upload reads an unbounded request body into memory and disk

**Severity: High — memory/disk exhaustion can stall or crash the desktop server.**

[`src/server/app.py`](src/server/app.py) reads the complete upload into RAM with `await request.body()` (line 787), then writes it in one operation (790). There is no request-size cap, streaming, free-space check, or upload timeout. A long walkthrough or a crafted request can consume large amounts of RAM; on low end machines, ordinary long recordings may also cause avoidable memory pressure.

**Recommendation:** Enforce a documented maximum recording size, stream request chunks to a temporary file, and atomically rename after successful completion. Clean up incomplete temporary uploads and return `413` when the limit is exceeded.

### 4. State refresh performs repeated full filesystem scans

**Severity: High performance issue for large lead collections and slow disks.**

[`src/server/app.py`](src/server/app.py) enumerates every workspace batch directory on each `/api/state` request (398), scans each lead's recordings directory when the DB flag is false (451–461), and may scan every account directory in a batch to seed missing rows and read JSON sidecars (415–443). The endpoint also queries distinct batches and then reloads the selected batch's lead rows. The browser calls this refresh on many actions (for example, `refresh()` at [`web/script.js`](web/script.js#L452) and numerous action handlers), so the cost grows with the whole workspace rather than the visible page. `base.iterdir()` at line 398 is outside an `OSError` guard, so an unreadable or unavailable configured root can fail the whole state request.

**Recommendation:** Cache batch names with explicit invalidation when app operations create/remove batches; do legacy filesystem discovery once per batch or move it to a background migration; rely on `has_recording` and update that flag on recording changes instead of probing every lead on each refresh. Guard root enumeration errors and return a usable empty/disk-warning state.

### 5. SQLite write contention can silently leave lead status stale

**Severity: Medium — intermittent UI stalls under concurrent local work.**

[`src/storage/d1.py`](src/storage/d1.py) opens local SQLite connections with `timeout=15` (542) and sets `PRAGMA busy_timeout=5000` (546), so the effective busy wait is five seconds. [`src/server/app.py`](src/server/app.py) performs small writes from event/status paths (277–292), while worker threads and user requests can also write. WAL allows readers alongside a writer, but SQLite still serializes writers. `emit()` catches and discards database exceptions (291–292), so a lock timeout can leave the event stream showing a new status while the stored lead row remains stale.

**Recommendation:** Keep write transactions short, batch related status/log updates where possible, and report or retry persistence failures instead of silently swallowing them. Consider whether logging every non-log event in the database is necessary in addition to streaming it to subscribers.

### 6. D1 mode turns ordinary database operations into many serial HTTPS requests

**Severity: Medium/High performance issue in cloud mode; amplified by refresh and worker status updates.**

[`src/storage/d1.py`](src/storage/d1.py) sends one HTTP POST per `execute()` call (137–160). The adapter's `executemany()` loops through parameters and calls `_query()` once per row (172–175); `executescript()` similarly issues one request per statement (177–211). The server's state seeding and settings initialization contain loops of individual writes, and `emit()` performs independent DB writes for state transitions (app.py 277–292). Thus network latency, rather than SQL work, dominates common operations in D1 mode.

**Recommendation:** Implement true D1 batch requests for independent statements, use bulk inserts/upserts for seed and sync operations, avoid logging nonessential high-volume events to D1, and reuse a batch-level database operation where atomicity is needed. Add a request-count budget to representative state/build workflows.

### 7. Manual offline-to-D1 sync loads entire tables into memory and silently skips failures

**Severity: Medium — scalability and data-integrity risk as history grows.**

[`src/storage/d1.py`](src/storage/d1.py) reads all local leads, revisions, logs and all corresponding remote rows into Python lists/maps during `sync_local_to_d1()` (366–368, 399–410, 481–495). Each item can then produce another network query. For a long-lived workspace this creates large memory spikes and slow syncs. Several per-row failures are caught and ignored (for example deleted lead failures at 359–365 and remote table reads at 374–375), while the function may still return a successful-looking count and clear sync metadata at 520–524. That can lose pending changes without a clear report.

**Recommendation:** Sync in bounded pages/batches and only clear dirty/deletion metadata after confirmed success. Return structured counts and failed keys, and make partial sync visible to the user.

### 8. `run_streaming()` uses an unbounded output queue and flushes each line

**Severity: Medium — memory and I/O pressure for verbose child processes.**

[`src/core/common.py`](src/core/common.py) places subprocess output into an unbounded `queue.Queue` from a reader thread (219–229). If the child emits faster than the consumer can format, print, log, and flush each line (260–267), memory can grow without limit. Per-line file flushes also cause excessive disk I/O on slower machines, especially when the external builder is verbose.

**Recommendation:** Bound the queue and define backpressure or controlled dropping for console-only output; batch log writes and flush periodically / on completion. Preserve complete diagnostic logs by streaming to disk independently of slower UI/event reporting.

### 9. Revision history can grow an unbounded queue with no duplicate/staleness guard

**Severity: Medium — runaway work / disk growth from repeated submissions.**

[`src/server/app.py`](src/server/app.py) accepts revisions and inserts each one into a queue without a size limit (1115–1131), and backups are copied for every revision in [`src/pipeline/revisions.py`](src/pipeline/revisions.py#L97). The app prevents a batch build from starting while revisions are queued, but users can queue repeated expensive model calls for the same lead. The queue and backup history have no retention policy.

**Recommendation:** Bound pending revision count per lead and globally, expose cancellation for queued items, and add an explicit backup retention policy that never deletes the active rollback point.

### 10. Invalid stage values can be written through the general lead edit endpoint

**Severity: Medium — inconsistent records and UI behavior.**

The dedicated stage endpoint validates values against the supported stage set ([`src/server/app.py`](src/server/app.py#L1041)), but the general `PUT /api/lead/{handle}` endpoint accepts `LeadEdit.stage` as an unrestricted string and writes it directly (1026–1029). A malformed or direct API request can create an unknown stage; the frontend then silently renders it as `new` via `stageOf()` in [`web/script.js`](web/script.js), while the DB retains the invalid value.

**Recommendation:** Apply the same stage validation to `LeadEdit` and use server-side request constraints for all enum-like fields.

### 11. Forced builds can overwrite a newer R2 site with stale local files

**Severity: Medium — data loss when using a cloud-only site.**

`revise()` explicitly downloads a newer R2 site before modifying it ([`src/pipeline/revisions.py`](src/pipeline/revisions.py#L47)), but `process_account()` in [`src/pipeline/builder.py`](src/pipeline/builder.py#L122) does not perform the same freshness check. With `force` or `rescrape`, it removes the local site at lines 194–196, builds a replacement, then uploads that tree to R2 at 259–267. If another teammate has published newer files to R2 while this machine has a stale local copy, the forced build can overwrite the newer site.

**Recommendation:** Before any operation that mutates or replaces a site, compare cloud/local versions and fetch the current cloud tree when R2 is newer. Treat upload as a publish step only after validation succeeds.

### 12. Batch deletion can leave partial state when cloud operations fail

**Severity: Medium — inconsistent local/remote storage.**

The delete route removes local files before calling R2 deletion and then deletes DB records in [`src/server/app.py`](src/server/app.py) (roughly 978–1005). An R2 exception after the local deletion aborts the request before the database cleanup; the user is left with a missing local folder, existing DB lead, and possibly partially deleted remote assets. Conversely, storage helpers such as `delete_site_assets()` and `delete_lead_assets()` count requested objects but do not inspect `delete_objects` response errors.

**Recommendation:** Make deletion an explicit staged operation: record intent, report per-store success/failure, check R2 deletion errors, and allow safe retries. Avoid removing the database row until the chosen deletion policy has completed.

## Performance opportunities

1. **Avoid rewriting the whole dashboard for every interaction.** The frontend repeatedly rebuilds board/list markup; for large batches, render only changed cards and virtualize long lists. Keep a stable lead map keyed by `(batch, handle)` to avoid repeated linear `find()` scans.
2. **Reduce preview image requests.** [`web/script.js`](web/script.js) puts a profile image `<img>` on every card (see `avatarHtml` near line 394), including a request that can 404 for each lead. Lazy-load images and use a generated/color avatar when the image is not visible.
3. **Make R2 uploads concurrency configurable and bounded by file size.** `upload_site()` uses six concurrent uploads (r2.py around 430); for memory-limited machines or large assets, process a bounded number of files and consider multipart upload for large objects. Keep cloud concurrency separate from pipeline worker count.
4. **Use immutable caching for static app assets.** `styles()` and `script()` return files without cache validators. Hash/version static assets and set a long cache lifetime; retain no-cache for mutable preview content.
5. **Avoid per-item backup copies of large sites.** Both builds and revisions copy complete site trees. Keep recoverability while reducing disk churn through content-addressed/incremental snapshots or filesystem reflinks where supported, with a portable copy fallback.
6. **Reduce scraper wall time.** `load_posts()` can perform up to 25 scroll iterations, each waiting 700–1300 ms and attempting modal dismissal (`src/pipeline/scraper.py` 201–215). Use an adaptive stop condition and avoid repeating expensive locator probes when the page has not changed. Keep conservative limits to avoid destabilizing scraping.

## Suggested order of work

1. Fix invalid pipeline subprocess paths and verify build, scrape-only, and revision entry points.
2. Decide and document the security model; enforce it at the API if the dashboard is meant to be shared or password-protected.
3. Cap and stream recording uploads.
4. Remove full workspace scans from the frequent `/api/state` path.
5. Batch D1 requests and bound sync/queue/log memory and disk growth.
6. Add validation and retry-safe storage operations for edits, stage updates, and deletion.

## Audit limits

This was a static source review. I did not execute the application, install dependencies, or run tests. Findings about the invalid subprocess paths and client-only authentication follow directly from the checked-in paths and code; runtime-specific impact may vary with packaging or environment wrappers.
