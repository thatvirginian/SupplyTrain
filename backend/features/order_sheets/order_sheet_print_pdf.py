# =============================================================================
# backend/features/order_sheets/order_sheet_print_pdf.py
# =============================================================================
# An order template printed as blank count sheets, in the same style as the
# submitted order PDF (Order History): the Anita's logo (core/assets/
# anitas_header_logo.png, text if missing) + store name, details
# on the right, a red rule, then each section as a red bar over
# Product · Unit · O/H · Par · Ord · ✓ with shaded rows, flowing down two columns.
# O/H, Ord and ✓ are left blank to fill in; Par is that store's par for that day.
# One page (or more, when long) per store and count day.
#
#   build_template_print_pdf(data) -> bytes
#       data = order_sheet_template_routes._print_data(...):
#         {template_name, printed_at, pages: [{location_name, abbreviation, day_label,
#          day_name, schedule_note, show_codes, rows: [{kind: 'section', name} |
#          {kind: 'item', name, unit, par, pack, code} |
#          {kind: 'unit', unit}  <- another count unit of the item above: its own O/H row]}]}
#
# Rows are as tall as the page allows (room to write), between ROW_MIN and ROW_MAX.
# Vendor sheets (show_codes) get a Code column.
# =============================================================================

import io
import math
import os

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.units import inch
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.platypus import (BaseDocTemplate, Frame, PageTemplate, NextPageTemplate, PageBreak,
                                CondPageBreak, Table, TableStyle, Paragraph, Spacer, Flowable)

RED   = colors.HexColor('#C0392B')
DARK  = colors.HexColor('#1a1a1a')
GREY  = colors.HexColor('#666666')
LGREY = colors.HexColor('#f2f2f2')
DGREY = colors.HexColor('#dddddd')
WHITE = colors.white

PAGE_W, PAGE_H = letter
MARGIN  = 0.4 * inch
HDR_H   = 1.08 * inch
COL_GAP = 6
COL_W   = (PAGE_W - 2 * MARGIN - COL_GAP) / 2
BODY_H  = PAGE_H - 2 * MARGIN - HDR_H - 8

LOGO    = os.path.join(os.path.dirname(__file__), '..', '..', 'core', 'assets', 'anitas_header_logo.png')
LOGO_W  = 3.3 * inch
try:
    from reportlab.lib.utils import ImageReader
    _iw, _ih = ImageReader(LOGO).getSize()
    LOGO_RATIO = _ih / _iw
except Exception:            # no logo file: the header falls back to text
    LOGO_RATIO = 0.144

ROW_MAX = 17.0
ROW_MIN = 10.5
BAR_H   = 11.0      # red section bar
SUB_H   = 11.0      # Product / Unit / ... header row


class _Check(Flowable):
    """A small drawn check mark for the ✓ column header (no font needed)."""

    def wrap(self, aw, ah):
        self._w = aw
        return aw, 6

    def draw(self):
        c, x = self.canv, self._w / 2 - 3
        c.setStrokeColor(DARK)
        c.setLineWidth(0.9)
        c.setLineCap(1)
        c.setLineJoin(1)
        p = c.beginPath()
        p.moveTo(x, 2.8)
        p.lineTo(x + 2.1, 0.5)
        p.lineTo(x + 6, 5.6)
        c.drawPath(p, stroke=1, fill=0)


def _widths(show_codes):
    if show_codes:   # Product | Code | Unit | O/H | Par | Ord | ✓
        f = [0.34, 0.15, 0.13, 0.11, 0.09, 0.12, 0.06]
    else:            # Product | Unit | O/H | Par | Ord | ✓
        f = [0.42, 0.14, 0.13, 0.10, 0.14, 0.07]
    return [COL_W * x for x in f]


def _fit(text, width, font, size):
    text = text or ''
    if stringWidth(text, font, size) <= width:
        return text
    while text and stringWidth(text + '…', font, size) > width:
        text = text[:-1]
    return text + '…'


MIN_START = 3       # a section starts in the next column unless this many lines fit under its header
SPACER    = 4


def _sections(page):
    """[(name, item_count)] in order."""
    out = []
    for r in page['rows']:
        if r['kind'] == 'section':
            out.append([r['name'], 0])
        elif out:
            out[-1][1] += 1          # an item row or an extra count-unit row
        else:
            out.append(['', 1])
    return out


def _columns_needed(sections, h):
    """How many columns the sections take at row height h (same rules as the layout)."""
    cols, left = 1, BODY_H
    for _, n in sections:
        head = BAR_H + SUB_H
        if left < head + min(n, MIN_START) * h:
            cols, left = cols + 1, BODY_H
        left -= head
        while n:
            fit = int(left // h)
            if fit >= n:
                left -= n * h
                n = 0
            else:
                n -= max(fit, 0)
                cols, left = cols + 1, BODY_H - head      # header repeats in the next column
        left -= SPACER
    return cols


def _row_height(page):
    """Tallest row (room to write) at which the sheet still fits one page (two columns)."""
    sections = _sections(page)
    if not sections:
        return ROW_MAX
    h = ROW_MAX
    while h > ROW_MIN and _columns_needed(sections, h) > 2:
        h -= 0.25
    return h


def _section_tables(page, h):
    """One Table per section: red bar, header row, then the lines (repeats its top rows on a break)."""
    show_codes = page.get('show_codes')
    widths = _widths(show_codes)
    fs = 8 if h >= 13 else 7
    bar = ParagraphStyle('b', fontName='Times-Bold', fontSize=8, leading=9, textColor=WHITE)
    head = ['Product', 'Code', 'Unit', 'O/H', 'Par', 'Ord'] if show_codes else ['Product', 'Unit', 'O/H', 'Par', 'Ord']
    par_col = 4 if show_codes else 3
    unit_col = 2 if show_codes else 1

    tables, current = [], None

    def flush():
        if current is None:
            return
        name, lines = current
        data = [[Paragraph(name, bar)] + [''] * (len(widths) - 1),
                head + [_Check()]]
        style = [
            ('SPAN', (0, 0), (-1, 0)),
            ('BACKGROUND', (0, 0), (-1, 0), RED),
            ('BACKGROUND', (0, 1), (-1, 1), LGREY),
            ('FONT', (0, 1), (-1, 1), 'Times-Bold', 7),
            ('TEXTCOLOR', (0, 1), (-1, 1), DARK),
            ('FONT', (0, 2), (-1, -1), 'Times-Roman', fs),
            ('TEXTCOLOR', (0, 2), (-1, -1), DARK),
            ('FONT', (par_col, 2), (par_col, -1), 'Times-Bold', fs + 1),
            ('TEXTCOLOR', (unit_col, 2), (unit_col, -1), GREY),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('LEFTPADDING', (0, 0), (-1, -1), 3), ('RIGHTPADDING', (0, 0), (-1, -1), 2),
            ('TOPPADDING', (0, 0), (-1, -1), 0), ('BOTTOMPADDING', (0, 0), (-1, -1), 1),
            ('LINEBELOW', (0, 1), (-1, -1), 0.25, DGREY),
            ('BOX', (0, 0), (-1, -1), 0.5, DGREY),
            # writing boxes: light lines between O/H, Par, Ord, ✓
            ('LINEBEFORE', (par_col - 1, 1), (-1, -1), 0.25, DGREY),
        ]
        shade, n_item = False, 0
        for i, r in enumerate(lines, start=2):
            unit_txt = _fit(r.get('unit') or '', widths[unit_col] - 5, 'Times-Roman', fs)
            if r['kind'] == 'unit':
                # an extra count unit of the line above: its own O/H box, same shading, no line between
                name_txt, code_txt, par_txt = '', '', ''
                style.append(('LINEABOVE', (0, i), (unit_col - 1, i), 0.6,
                              LGREY if shade else WHITE))
            else:
                n_item += 1
                shade = n_item % 2 == 0
                name_txt = _fit(r['name'], widths[0] - 5, 'Times-Roman', fs)
                code_txt = _fit(r.get('code') or '', widths[1] - 5, 'Times-Roman', fs) if show_codes else ''
                par_txt = r.get('par') or ''
            if show_codes:
                data.append([name_txt, code_txt, unit_txt, '', par_txt, '', ''])
            else:
                data.append([name_txt, unit_txt, '', par_txt, '', ''])
            if shade:
                style.append(('BACKGROUND', (0, i), (-1, i), LGREY))
        t = Table(data, colWidths=widths, rowHeights=[BAR_H, SUB_H] + [h] * len(lines), repeatRows=2)
        t.setStyle(TableStyle(style))
        tables.append(t)

    for r in page['rows']:
        if r['kind'] == 'section':
            flush()
            current = (r['name'] or '', [])
        else:
            if current is None:
                current = ('', [])
            current[1].append(r)
    flush()
    return tables


def build_template_print_pdf(data):
    buf = io.BytesIO()
    pages = data.get('pages') or []

    def header_for(page):
        def draw(canvas, doc):
            canvas.saveState()
            y_top = PAGE_H - MARGIN * 0.6

            if os.path.exists(LOGO):
                lw, lh = LOGO_W, LOGO_W * LOGO_RATIO
                canvas.drawImage(LOGO, MARGIN - 2, y_top - lh, width=lw, height=lh, mask='auto')
                name_y = y_top - lh - 0.24 * inch
            else:
                canvas.setFont('Helvetica-Bold', 11)
                canvas.setFillColor(RED)
                canvas.drawString(MARGIN, y_top - 0.2 * inch, "Anita's New Mexico")
                name_y = y_top - 0.5 * inch

            canvas.setFillColor(DARK)
            canvas.setFont('Helvetica-Bold', 14)
            canvas.drawString(MARGIN, name_y, page['location_name'] or '')
            name_w = stringWidth(page['location_name'] or '', 'Helvetica-Bold', 14)
            canvas.setFont('Helvetica', 7.5)
            canvas.setFillColor(GREY)
            canvas.drawString(MARGIN + name_w + 8, name_y + 1, f"{data['template_name']} · Count sheet")

            # Right side: details, then lines to fill in
            meta_x = PAGE_W - MARGIN - 2.4 * inch
            lines = [('Count day', page.get('day_name') or '—')]
            if page.get('schedule_note'):
                lines.append(('Repeats', page['schedule_note']))
            lines.append(('Pars as of', data.get('printed_at', '')))
            y = y_top - 0.1 * inch
            for label, val in lines:
                canvas.setFont('Helvetica', 6.5)
                canvas.setFillColor(GREY)
                canvas.drawString(meta_x, y, f'{label}:')
                canvas.setFont('Helvetica-Bold', 6.5)
                canvas.setFillColor(DARK)
                canvas.drawString(meta_x + 0.65 * inch, y, str(val))
                y -= 0.11 * inch
            for label in ('Date', 'Counted by', 'Entered by'):
                canvas.setFont('Helvetica', 6.5)
                canvas.setFillColor(GREY)
                canvas.drawString(meta_x, y, f'{label}:')
                canvas.setStrokeColor(DGREY)
                canvas.setLineWidth(0.5)
                canvas.line(meta_x + 0.65 * inch, y - 1.5, PAGE_W - MARGIN, y - 1.5)
                y -= 0.15 * inch

            canvas.setStrokeColor(RED)
            canvas.setLineWidth(1.5)
            canvas.line(MARGIN, y_top - HDR_H + 4, PAGE_W - MARGIN, y_top - HDR_H + 4)

            canvas.setFont('Helvetica', 6)
            canvas.setFillColor(GREY)
            canvas.drawRightString(PAGE_W - MARGIN, MARGIN * 0.5,
                                   f"{page['location_name']} · {page.get('day_label') or ''} · page {doc.page}")
            canvas.restoreState()
        return draw

    def frames():
        return [
            Frame(MARGIN, MARGIN, COL_W, BODY_H,
                  leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0, id='left'),
            Frame(MARGIN + COL_W + COL_GAP, MARGIN, COL_W, BODY_H,
                  leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0, id='right'),
        ]

    doc = BaseDocTemplate(buf, pagesize=letter, leftMargin=MARGIN, rightMargin=MARGIN,
                          topMargin=MARGIN, bottomMargin=MARGIN,
                          title=data['template_name'], author='SupplyTrain')

    if not pages:
        empty = {'location_name': data['template_name'], 'day_label': '', 'day_name': '—',
                 'schedule_note': 'not assigned to any store'}
        doc.addPageTemplates([PageTemplate(id='p0', frames=frames(), onPage=header_for(empty))])
        doc.build([Paragraph('This template is not assigned to any store.',
                             ParagraphStyle('e', fontName='Helvetica', fontSize=10, textColor=GREY))])
        return buf.getvalue()

    doc.addPageTemplates([PageTemplate(id=f'p{i}', frames=frames(), onPage=header_for(p))
                          for i, p in enumerate(pages)])
    story = []
    for i, page in enumerate(pages):
        if i:
            story += [NextPageTemplate(f'p{i}'), PageBreak()]
        h = _row_height(page)
        tables = _section_tables(page, h)
        if not tables:
            story.append(Paragraph('No products on this template.',
                                   ParagraphStyle('e', fontName='Helvetica', fontSize=10, textColor=GREY)))
        for n, t in enumerate(tables):
            # start a section in the next column when only a line or two would fit here
            story += [CondPageBreak(BAR_H + SUB_H + MIN_START * h), t]
            if n < len(tables) - 1:
                story.append(Spacer(1, SPACER))
    doc.build(story)
    return buf.getvalue()
