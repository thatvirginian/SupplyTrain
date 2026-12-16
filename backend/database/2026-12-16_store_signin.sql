-- =============================================================================
-- 2026-12-16  Store PIN sign-in (receiving step 1)
-- =============================================================================
-- RUN THIS BY HAND against the app's database, BEFORE deploying the code that
-- goes with it. Nothing in the app runs it for you.
--
-- Why
--   Stores now sign work with an employee PIN, like the commissary. Commissary
--   staff (drivers) may sign in on a store's device when they are clocked in at
--   a commissary; we keep WHERE they were clocked in, so a later step can allow
--   "Delivered" only for commissary staff.
--   Each store gets a cutoff time for commissary deliveries (used in step 2:
--   after the cutoff a delivered order is marked received automatically).
--
-- What it adds
--   operator_sessions.clocked_in_location_id   where the person was clocked in
--                                              on Toast when they signed in
--                                              (NULL = Toast could not be asked)
--   operator_signoffs.clocked_in_location_id   the same, kept on each sign-off
--   location_receiving_settings                one row per store: cutoff time
--                                              (no row / NULL = end of day)
--
-- What it does NOT do
--   It changes no existing data. The code that is live today keeps working
--   after this runs. Safe to run more than once.
-- =============================================================================

BEGIN;

ALTER TABLE public.operator_sessions
    ADD COLUMN IF NOT EXISTS clocked_in_location_id varchar(64);

ALTER TABLE public.operator_signoffs
    ADD COLUMN IF NOT EXISTS clocked_in_location_id varchar(64);

CREATE TABLE IF NOT EXISTS public.location_receiving_settings (
    location_id          varchar(64) PRIMARY KEY,     -- locations.store_guid
    commissary_cutoff    time,                        -- NULL = end of day
    updated_at           timestamptz NOT NULL DEFAULT now(),
    updated_by           varchar(256)
);

COMMIT;
