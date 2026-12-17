# =============================================================================
# backend/features/purchase_orders/order_names.py
# =============================================================================
# One ORDER NAME per purchase order, the same on every screen (order list, order
# page, commissary dashboard, pick screen, drop-off / receiving, PDF). Written
# for the commissary first (user, Dec 17: "whatever is clear to the commissary
# will be clear to the stores"). The order page, pick screen, drop-off and the
# printout show it as the TITLE:
#     <order name>
#     Store · Delivery <day> · #<id> · <n> items [· from <vendor> when not the commissary]
#     <reference: optional note line>
#
# The name (user, Dec 17 15:06-15:16), close to the paper sheets staff know:
#   - count-sheet order:  "<sheet name> - MON for TUE"   e.g. "AR - CM - FOOD 1 - MON for TUE"
#   - unscheduled order:  "<list name> - ADD" (ADD = additional, whatever the reason:
#     catering is still an additional food order); a second one from that list for that
#     store and delivery day: "- ADD 2". No list: "ADDITIONAL". No day pair (user 15:17).
#   - "MON for TUE" (regular orders only) = the day it was counted for the day it is delivered.
#   - never the reference: one order can cover several caterings. Store and reason have
#     their own columns (the sheet / list name already starts with the store code).
#   - both halves of a split (commissary + PFG) share the name; cancelled orders still
#     count, so a name never changes once given (a printed sheet stays right).
#   - anything else (old orders with no sheet): NULL; screens fall back to the vendor.
#
# ORDER_NAME_SQL is an SQL expression; format it with the purchase_orders alias:
#     ORDER_NAME_SQL.format(po='po') + ' AS order_name'
# =============================================================================

import re

# Unscheduled: "<list name> - ADD"; a second additional order from that list for
# that store and needed-by day: "- ADD 2". Counts PLACEMENTS (order_group, so both
# halves of a split share it), in the order they were placed. Cancelled ones
# still count. No list: "ADDITIONAL", "ADDITIONAL 2".
_LETTER_SQL = """(
    SELECT COUNT(DISTINCT COALESCE(nx.order_group::text, 'id' || nx.id))
    FROM purchase_orders nx
    WHERE nx.order_type = 'unscheduled'
      AND nx.location_id = {po}.location_id
      AND nx.expected_date IS NOT DISTINCT FROM {po}.expected_date
      AND nx.sheet_template_id IS NOT DISTINCT FROM {po}.sheet_template_id
      AND nx.id <= {po}.id
)"""

# "MON for TUE": the day the order was placed (counted) for the day it is delivered,
# like the paper sheets ("VN - FOOD - WED for THUR"). Postgres DY = MON, TUE, ...
_DAYS_SQL = """(to_char({po}.order_date, 'DY') || ' for '
                || to_char(COALESCE({po}.expected_date, {po}.order_date + 1), 'DY'))"""

ORDER_NAME_SQL = """(CASE
    WHEN {po}.order_type = 'unscheduled' THEN
        CASE WHEN {po}.sheet_template_id IS NOT NULL
             THEN (SELECT nt.name FROM sheet_templates nt WHERE nt.id = {po}.sheet_template_id) || ' - ADD'
             ELSE 'ADDITIONAL' END
        || (SELECT CASE WHEN n > 1 THEN ' ' || n::text ELSE '' END
            FROM (SELECT """ + _LETTER_SQL + """ AS n) counted)
    ELSE (SELECT nst.name || ' - ' || """ + _DAYS_SQL + """
          FROM sheet_submissions nss
          JOIN sheet_templates nst ON nst.id = nss.template_id
          WHERE nss.id = {po}.sheet_submission_id)
END)"""


def order_name_sql(po='po'):
    return ORDER_NAME_SQL.format(po=po)


def order_file_name(order_name, location_name, day, po_id, vendor_name=None):
    """'AR - CM - FOOD 1 - ADD 151.pdf' (the order name, then its #)."""
    parts = [order_name or ' '.join(x for x in [str(day)[:10] if day else '', location_name or '',
                                                vendor_name or 'Order'] if x), str(po_id)]
    name = ' '.join(p for p in parts if p)
    name = re.sub(r'[^A-Za-z0-9 ._-]+', '-', name)     # letters, digits, space . _ - only
    return re.sub(r'\s+', ' ', name).strip() + '.pdf'
