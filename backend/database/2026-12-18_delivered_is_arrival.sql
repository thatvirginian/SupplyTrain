-- =============================================================================
-- 2026-12-18  PART 1 of 2: Delivered becomes the one arrival time of an order
-- =============================================================================
-- RUN THIS BY HAND, BEFORE deploying the code that goes with it.
-- Safe to run more than once. Changes nothing but delivered_at.
--
-- Why (user, Dec 18: "we need a true cleanup")
--   An order had three end times: delivered_at (driver drop-off), received_at
--   (arrival, the day the Usage report counts a delivery) and fulfilled_at (the
--   store's Receive sign-off). For commissary orders received_at was just a copy
--   of the drop-off. From now on:
--     Delivered = delivered_at = when it arrived (every order; usage counts this)
--                   commissary: the driver's drop-off (delivered_by = driver)
--                   outside vendor / driver never tapped Delivered: when it was
--                   received, or noon on the delivery day if received automatically
--                   (delivered_by stays empty: no driver signed)
--     Received  = fulfilled_at = the store signed it in (or automatic)
--   received_at is retired. PART 2 (2026-12-18b_drop_received_at.sql), run AFTER
--   the deploy, copies anything written in between and removes the column.
--
-- What it does
--   delivered_at = received_at wherever received_at is set and differs. Usage
--   numbers do not change: the Usage report will read delivered_at, which then
--   holds exactly what received_at held.
-- =============================================================================

BEGIN;

-- Before: how many orders will change
SELECT
    count(*) FILTER (WHERE received_at IS NOT NULL AND delivered_at IS NULL)              AS fill_empty_delivered,
    count(*) FILTER (WHERE received_at IS NOT NULL AND delivered_at IS NOT NULL
                       AND abs(extract(epoch FROM received_at - delivered_at)) >= 60)       AS align_different_times,
    count(*) FILTER (WHERE received_at IS NOT NULL)                                         AS orders_with_arrival
FROM purchase_orders;

UPDATE purchase_orders
SET delivered_at = received_at
WHERE received_at IS NOT NULL
  AND delivered_at IS DISTINCT FROM received_at;

COMMIT;

-- Check (should be 0)
SELECT count(*) AS still_different
FROM purchase_orders
WHERE received_at IS NOT NULL AND delivered_at IS DISTINCT FROM received_at;
