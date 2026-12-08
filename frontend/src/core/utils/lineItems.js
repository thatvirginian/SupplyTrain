// lineItems.js: helpers for core/components/LineItemEditor.jsx
/** Lines → API payload: drops lines with no quantity.
 *  A line's extra number (e.g. on_hand on transfers) goes along when the line has it;
 *  blank → null. */
export function linesToPayload(lines, extraKey = null) {
  return lines
    .filter(l => parseFloat(l.quantity) > 0)
    .map(l => {
      const row = { product_id: l.product_id, quantity: parseFloat(l.quantity), unit_id: l.unit_id || null }
      if (extraKey) {
        const v = l[extraKey]
        row[extraKey] = v === undefined || v === null || v === '' ? null : parseFloat(v)
      }
      return row
    })
}
