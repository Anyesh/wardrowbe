# Wardrowbe Reliability & Outfit Workflow Upgrade

## Change 00 audit (2026-11-15)

This document records the application implementation boundary before any
data-model change. It is deliberately based on the checked-out source, not on
a production database or assumptions about a user’s history.

### Current architecture

| Concern | Current implementation | Finding |
| --- | --- | --- |
| Persistence | PostgreSQL 15, Alembic, SQLAlchemy async models | `outfits`, `outfit_items`, `user_feedback`, `item_history`, and `wash_history` are the relevant existing tables. |
| Outfit selection | `backend/app/models/outfit.py` and `services/external_outfit_service.py` | An external suggestion is an `Outfit(source=external, status=pending)`. It has no revision field or history. |
| Recorded wear | `UserFeedback.worn_at` plus one `ItemHistory` row per selected item | This is a single mutable slot, not an event ledger. `ItemService.record_wears` increments cached counts and laundry counters. |
| Current-day feedback | `POST /api/v1/outfits/{id}/feedback` in `api/outfits.py` | The route always uses `get_user_today`; callers cannot provide an historical `worn_on`. |
| Manual historical wear | `POST /api/v1/outfits/studio` | `mark_worn=true` creates a **new** manual outfit and its wear history. It cannot attach a wear to an existing saved suggestion. |
| Image source | `ClothingItem.image_path`, `thumbnail_path`, `medium_path`, `original_image_path` and `ItemImage` | Signed API URLs already exist; there is no server-side deterministic outfit-board renderer. |

### Observed defect and baseline

`tests/test_reliability_outfit_workflow.py` contains an expected-failure
fixture for the historical regression: an external pending outfit scheduled for
2026-11-13 cannot be marked as worn on that requested historical day via the
existing feedback route. The route substitutes the account’s current local day.
The test must be converted to a normal passing acceptance test when Change 02
ships; no production record is created or backfilled by this test.

### Delivery map

| Change | Application files | Dependencies |
| --- | --- | --- |
| 00 | this document; `backend/tests/test_reliability_outfit_workflow.py` | none |
| 01 | `models/outfit.py`, `models/item.py`, new `services/wear_service.py`, Alembic revision, API response/read serializers, confirmation-receipt binding, idempotency constraints, reconciliation CLI, and domain tests | 00 |
| 02 | `api/outfits.py`, `services/wear_service.py`, schemas and API tests | 01 |
| 03 | same wear service/routes and tests | 01–02 |
| 04 | outfit revision service/routes/schema and tests | 01 |
| 05 | wear correction service/routes/schema and tests | 01, 04 |
| 06 | outfit/event read serializers and date query | 01–05 |
| 07 | image board service, authenticated endpoint, source-manifest and binary-log-redaction tests | 06 |
| 08 | optional feature-flagged reference-preview adapter | 07 |
| 09 | item schemas/model migration and tag provenance tests | 01 |
| 10 | recommendation selection policy/tests | 06–09 |
| 11 | cross-boundary confirmation/idempotency and log-redaction verification, integration tests, metrics, reconciliation CLI, rollout/recovery docs | throughout |

### Migration and compatibility strategy

1. Introduce `outfit_revisions`, `wear_events`, and `wear_event_items` additively.
   Existing `user_feedback` and `item_history` remain readable during rollout.
2. Backfill only a reviewable ledger representation of existing confirmed data;
   do not infer a wear from a pending outfit and do not modify production data
   automatically. The migration must be idempotent and emit a reconciliation
   report before any optional cache repair.
3. Make active wear events authoritative for new reads and writes, while keeping
   legacy response fields derived for old clients during the compatibility
   window.
4. Keep cached `wear_count`, `last_worn_at`, and laundry values transactional.
   Wear reversal/correction recalculates affected values from active events and
   existing wash history; it never creates a wash.
5. Bind confirmation receipts to user, operation, outfit/event, item snapshot,
   date, revision, expiry, and idempotency key. Tokens and image bytes never
   enter logs.

### Known design decisions to resolve in Change 01

* Whether more than one intentional active wear event may exist for one outfit
  on the same local day. The default implementation will reject an identical
  accidental repeat while retaining a path for explicitly distinct events only
  if the existing product contract requires it.
* How to represent pre-ledger legacy `ItemHistory` rows in reconciliation
  without erasing their audit value. The migration plan must document the
  mapping and rollback boundary before it is enabled.
* The existing schema has no stored account-local date for a wear event beyond
  `date`; new events will persist the requested `YYYY-MM-DD` exactly and use
  the user timezone only to interpret relative dates at the API boundary.
