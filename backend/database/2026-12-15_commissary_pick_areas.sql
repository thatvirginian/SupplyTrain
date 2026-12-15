-- =============================================================================
-- 2026-12-15  Picking commissary orders from storage areas (step 1)
-- =============================================================================
-- RUN THIS BY HAND against the app's database, BEFORE deploying the code that
-- goes with it. Nothing in the app runs it for you. The code that is live today
-- keeps working after this runs (it never reads the new columns / table).
--
-- What it does
--   1. vendors.commissary_location_id: the commissary LOCATION (Toast location,
--      locations.store_guid) a commissary VENDOR is. One to one: a vendor is at
--      most one location, a location at most one vendor. Its storage areas are
--      what that vendor's items can be picked from.
--      Filled in automatically when there is exactly one commissary location and
--      exactly one active commissary vendor; otherwise set it on the Vendors page.
--   2. location_vendor_items.pick_area_id: on a store's assignment to a
--      commissary vendor item, the storage area it is normally picked from.
--      NULL = Main.
--   3. purchase_order_item_picks: where each picked line actually came from,
--      one row per area (a line can be split across areas), in the line's unit
--      and in base units. Later: estimated stock per area subtracts these.
--
-- It changes no existing row except the one automatic link in 1.
-- Safe to run more than once.
-- =============================================================================

BEGIN;

-- 1. Commissary vendor -> its commissary location (one to one) ----------------
ALTER TABLE public.vendors
    ADD COLUMN IF NOT EXISTS commissary_location_id varchar(64);

CREATE UNIQUE INDEX IF NOT EXISTS vendors_commissary_location_unique
    ON public.vendors (commissary_location_id)
    WHERE commissary_location_id IS NOT NULL;

COMMENT ON COLUMN public.vendors.commissary_location_id IS
    'For a commissary vendor: the commissary location (locations.store_guid) it is. Its storage areas are where its items are picked from. One vendor per location.';

DO $$
DECLARE
    n_loc    int;
    n_vendor int;
    loc      text;
BEGIN
    SELECT COUNT(*), MIN(store_guid::text) INTO n_loc, loc FROM public.locations WHERE is_commissary;
    SELECT COUNT(*) INTO n_vendor FROM public.vendors WHERE is_commissary AND active;
    IF n_loc = 1 AND n_vendor = 1
       AND NOT EXISTS (SELECT 1 FROM public.vendors WHERE commissary_location_id IS NOT NULL) THEN
        UPDATE public.vendors SET commissary_location_id = loc
        WHERE is_commissary AND active;
        RAISE NOTICE 'Linked the commissary vendor to commissary location %', loc;
    ELSE
        RAISE NOTICE 'Not linked automatically (% commissary locations, % active commissary vendors, or already linked): set it on the Vendors page', n_loc, n_vendor;
    END IF;
END $$;

-- 2. A store's normal pick area for a commissary item ---------------------------
ALTER TABLE public.location_vendor_items
    ADD COLUMN IF NOT EXISTS pick_area_id integer REFERENCES public.storage_areas(id) ON DELETE SET NULL;

COMMENT ON COLUMN public.location_vendor_items.pick_area_id IS
    'Commissary vendor items only: the storage area this store''s product is normally picked from. NULL = Main.';

-- 3. Where each picked line came from -------------------------------------------
CREATE TABLE IF NOT EXISTS public.purchase_order_item_picks (
    id                      serial PRIMARY KEY,
    purchase_order_item_id  integer       NOT NULL REFERENCES public.purchase_order_items(id) ON DELETE CASCADE,
    storage_area_id         integer       NOT NULL REFERENCES public.storage_areas(id),
    quantity                numeric(12,4) NOT NULL CHECK (quantity >= 0),   -- in the line's order unit
    unit_id                 integer       REFERENCES public.units(id),
    base_quantity           numeric(12,4),
    base_unit_id            integer       REFERENCES public.units(id),
    picked_by               varchar(256),
    picked_at               timestamptz   NOT NULL DEFAULT now(),
    CONSTRAINT purchase_order_item_picks_unique UNIQUE (purchase_order_item_id, storage_area_id)
);

CREATE INDEX IF NOT EXISTS purchase_order_item_picks_area_idx
    ON public.purchase_order_item_picks (storage_area_id, picked_at);

COMMENT ON TABLE public.purchase_order_item_picks IS
    'Where a picked commissary order line came from: one row per storage area; the rows add up to the picked amount.';

COMMIT;

-- Check: which vendor is linked to which commissary location
SELECT v.id, v.name, v.commissary_location_id, l.location_name
FROM public.vendors v
LEFT JOIN public.locations l ON l.store_guid::text = v.commissary_location_id
WHERE v.is_commissary
ORDER BY v.active DESC, v.name;
