-- =============================================================================
-- 2026-12-16c  One PIN per person across stores (match by Toast v2EmployeeGuid)
-- =============================================================================
-- RUN THIS BY HAND against the app's database, BEFORE deploying the code that
-- goes with it. Safe to run more than once.
--
-- Why
--   Toast gives a person a separate profile, with its own guid, at each location.
--   v2EmployeeGuid is the same at every location (checked Dec 16 on live data:
--   Norma A. has 11 guids and one v2EmployeeGuid). PINs were matched on guid, so
--   a PIN given at Vienna was not found at Fairfax. Now a PIN matches a Toast
--   profile by guid or by v2EmployeeGuid (already stored on employee_pins).
--
-- What it adds
--   employee_pins.v2_checked_at              when the app looked up a missing
--                                            v2EmployeeGuid in Toast (filled in
--                                            automatically for older PINs)
--   index on employee_pins.toast_v2_employee_guid
--   operator_sessions.toast_employee_guid    which store's Toast profile signed in
--
-- It changes no existing row.
-- =============================================================================

BEGIN;

ALTER TABLE public.employee_pins
    ADD COLUMN IF NOT EXISTS v2_checked_at timestamptz;

CREATE INDEX IF NOT EXISTS idx_employee_pins_v2 ON public.employee_pins (toast_v2_employee_guid);

ALTER TABLE public.operator_sessions
    ADD COLUMN IF NOT EXISTS toast_employee_guid varchar(64);

COMMIT;

-- Check: PINs and their Toast person ID (blank = will be looked up on first use)
SELECT display_name, toast_employee_guid, toast_v2_employee_guid FROM public.employee_pins ORDER BY display_name;
