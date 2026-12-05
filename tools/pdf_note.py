"""PDF -> Samsung-Notes-Notiz mit Textfeldern (Arbeitsblaetter, Tabellen, Ankreuzfelder ausfuellen).

Befehle:
  python tools/pdf_note.py info   <datei.pdf|datei.sdocx>          Seiten + Tabellenzellen als JSON
  python tools/pdf_note.py fill   <datei.pdf|datei.sdocx> <antworten.json> <ausgabe.sdocx>

Eingabe .pdf   -> neue Notiz; jede (nicht leere) PDF-Seite wird wie in Samsung Notes eine eigene
                 einseitige PDF, alle untereinander auf einer langen Notizseite.
Eingabe .sdocx -> vorhandene Samsung-Notiz (mit importierter PDF) wird um Textfelder ergaenzt.

antworten.json:
  {"eintraege": [
     {"seite": 1, "zelle": [0, 3, 2], "text": "MUSS"},     # Seite (ab 1), [Tabelle, Zeile, Spalte] aus 'info'
     {"seite": 2, "rect": [505, 190, 515, 201], "text": "X"},  # Rechteck in PDF-Punkten der Seite
     {..., "size": 7, "bold": true, "farbe": "#FF3636", "align": "links"},
     {..., "text": "...", "unterstrichen": true, "durchgestrichen": true},  # Textformat des Textfelds (kein Strich)
     {"seite": 1, "zelle": [0, 2, 1], "kreuz": true},          # Stiftstriche statt Text (radierbar):
     {"seite": 1, "rect": [...], "haken": true},               #   Haken (Groesse wie Kreuz)
     {"seite": 1, "rect": [...], "unterstreichen": true},      #   Linie knapp unter dem Rechteck (Text der PDF)
     {"seite": 1, "rect": [...], "durchstreichen": true},      #   Linie durch die Mitte (Text der PDF)
     {"seite": 1, "rect": [...], "einkreisen": true},          #   Ellipse um das Rechteck
     {"seite": 1, "rect": [...], "umrahmen": true},            #   Kasten um das Rechteck
     {"seite": 1, "rect": [...], "pfeil": "links"},            #   Pfeil zeigt von links/rechts/oben/unten aufs Rechteck
     {"seite": 1, "pfeil": true, "von": [x, y], "nach": [x, y]}  # Pfeil zwischen zwei Punkten (PDF-Punkte)
  ]}
Statt "rect"/"zelle" geht bei Stiftformen auch "suche": "Wortlaut" (Textstelle auf der PDF-Seite).
Textmarker (eckiger Markierer, radierbar): {"seite": 1, "suche": "Wortlaut", "markieren": true} oder mit rect/zelle;
  bei Texteintraegen ("text": ...) markiert "markieren": true den eigenen Text Zeile fuer Zeile.
  "markerfarbe": rot | orange (Standard) | tuerkis | hellblau | lila | gelb (nur auf Wunsch) | dunkelblau (selten) | "#RRGGBB"
  (nie Schwarz), "deckkraft": 50 (Prozent, Standard). Die Dicke wird aus der Zeilenhoehe berechnet.
Schriftregel: Groesse 7, wenn der Text einzeilig in die Zelle passt. Sonst wird die Schrift bis 5 verkleinert;
passt es dann immer noch nicht, wird bei 7 umgebrochen. Das Feld darf ueber den Zellrahmen ragen, der Text nicht.
"""
import hashlib, io, json, struct, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
from sdocx import Sdocx, Page, TextBox, u32
import layout
import pdfplumber, pypdf

ROOT = Path(__file__).parent.parent
TEMPLATE = ROOT / 'vorlagen' / 'zwei_tabellen.sdocx'     # Notiz mit PDF-Hintergruenden
_td = Sdocx(ROOT / 'vorlagen' / 'testdokument.sdocx')
TPL_BOX = Page(_td.get(_td.page_name)).textboxes()[0]
PAGE_W = 1848
MIN_PAGE_H = 5226
MARKER_TEXT_FAKTOR = 0.975          # alt (Runde M), nur noch Rueckfall ohne Roboto
_FONT_DIR = ROOT / 'fonts'          # Roboto optional in fonts/ (Apache License 2.0); fehlt sie, gilt der Rueckfall
ROBOTO = {False: str(_FONT_DIR / 'Roboto-Regular.ttf'), True: str(_FONT_DIR / 'Roboto-Bold.ttf')}
ROBOTO_EM = 5.06                    # Samsung-Schriftgroesse s -> Roboto mit s * 5.06 px (gemessen an Runde M3)
MARKER_UEBERSTAND = 0.25           # Markierung ragt links und rechts 0.25 x Strichbreite ueber den Text
TEXT_X0 = 40.5                      # Textanfang (Schriftursprung) rechts vom Feldrand


def _ink(line, size, bold=False):
    """Sichtbare Tinte einer Textzeile (x0, x1) relativ zum Schriftursprung, mit Roboto gemessen."""
    try:
        from PIL import ImageFont
        f = ImageFont.truetype(ROBOTO[bold], 1000)
        b = f.getbbox(line)
        k = ROBOTO_EM * size / 1000
        return b[0] * k, b[2] * k
    except Exception:
        return 0.0, MARKER_TEXT_FAKTOR * layout.text_width(line, size, bold)
SHAPES = ('haken', 'unterstreichen', 'durchstreichen', 'einkreisen', 'umrahmen', 'pfeil')
HALF_PAD_X, HALF_PAD_Y = layout.PAD_X / 2, layout.PAD_Y / 2


# ------------------------------------------------------------------ Seitenkopf: PDF-Hintergruende
def _bg_list_pos(d):
    p = d.find(b'\xfc\xfc\xfc\xff', 0, u32(d, 0))
    return p + 8                                       # u32 Anzahl


# Beobachtetes Muster (Vorlagen mit 1 und 2 PDF-Seiten):
#   u32 Anzahl
#   1. Eintrag (22 B): u16 Medien-ID, u32 PDF-Seite, u32 links, u32 oben, u32 rechts, u32 unten
#   weitere   (24 B): u16 Medien-ID, u16 0, u32 PDF-Seite, u32 links, u32 oben, u32 rechts, u32 unten
#   bei >1 Eintrag: u32 Gesamthoehe
# Fuer mehr als 2 PDF-Seiten ist das Muster noch nicht am Geraet bestaetigt.
def read_backgrounds(d):
    """[(media_id, pdf_seite, l, t, r, b)] aus dem Seitenkopf."""
    c = _bg_list_pos(d)
    n, o, out = u32(d, c), c + 4, []
    for k in range(n):
        mid = struct.unpack_from('<H', d, o)[0]
        o += 2 if k == 0 else 4
        out.append((mid,) + struct.unpack_from('<5I', d, o)); o += 20
    return out


def write_backgrounds(d, bgs, page_h):
    d = bytearray(d)
    head = u32(d, 0)
    c = _bg_list_pos(d)
    new = struct.pack('<I', len(bgs))
    for k, (mid, pidx, l, t, r, b) in enumerate(bgs):
        new += struct.pack('<H', mid) + (b'' if k == 0 else b'\x00\x00') + struct.pack('<5I', pidx, l, t, r, b)
    if len(bgs) > 1:
        new += struct.pack('<I', bgs[-1][5])            # Gesamthoehe (nur bei mehreren Seiten)
    delta = len(new) - (head - c)
    d[c:head] = new
    struct.pack_into('<I', d, 0, head + delta)
    layer = head + delta
    struct.pack_into('<I', d, layer + 8, u32(d, layer + 8) + delta)   # absoluter Verweis der Ebene
    struct.pack_into('<I', d, 0x1a, page_h)
    return bytes(d)


def write_media_info(pdfs):
    """mediaInfo.dat nur mit den PDF-Seiten. pdfs: [(id, name, bytes)]"""
    out = bytearray(struct.pack('<IH', 0x157c, len(pdfs)))
    now = int(time.time() * 1e6)
    for mid, name, data in pdfs:
        nm = name.encode('utf-16le')
        body = (struct.pack('<IH', mid, len(name)) + nm + hashlib.sha256(data).hexdigest().encode()
                + struct.pack('<HQB', 1, now, 1))
        out += struct.pack('<I', len(body)) + body
    return bytes(out + b'EOFX')


# ------------------------------------------------------------------ Notiz oeffnen / anlegen
class PdfNote:
    """s: Sdocx; pages: [{'pdf': bytes, 'w': pt, 'h': pt, 'rect': (l, t, r, b) in Notiz-Pixeln}]"""

    def __init__(self, s, pages):
        self.s, self.pages = s, pages

    @classmethod
    def from_sdocx(cls, path):
        s = Sdocx(path)
        d = s.get(s.page_name)
        media = {}
        for i, b in s.entries:
            if i.filename.startswith('media/') and i.filename.endswith('.pdf'):
                media[int(i.filename[6:].split('@')[0])] = b
        pages = []
        for mid, pidx, l, t, r, b in read_backgrounds(d):
            with pdfplumber.open(io.BytesIO(media[mid])) as pdf:
                pg = pdf.pages[pidx]
                pages.append({'pdf': media[mid], 'idx': pidx, 'w': pg.width, 'h': pg.height, 'rect': (l, t, r, b)})
        return cls(s, pages)

    @classmethod
    def from_pdf(cls, path, skip_blank=True):
        reader = pypdf.PdfReader(str(path))
        singles = []
        with pdfplumber.open(path) as pdf:
            for k, pg in enumerate(pdf.pages):
                blank = not (pg.chars or pg.images or pg.rects or pg.lines or pg.curves)
                if skip_blank and blank:
                    continue
                w = pypdf.PdfWriter(); w.add_page(reader.pages[k])
                buf = io.BytesIO(); w.write(buf)
                singles.append((k + 1, buf.getvalue(), float(pg.width), float(pg.height)))
        s = Sdocx(TEMPLATE)
        for i, _ in list(s.entries):
            if i.filename.startswith('media/') and i.filename.endswith('.pdf'):
                s.remove_entry(i.filename)
        base = int(time.time() * 1000)
        pdfs, bgs, pages, top = [], [], [], 0
        for mid, (orig, data, pw, ph) in enumerate(singles):
            name = f'{mid}@pdf_{base + mid}.pdf'
            pdfs.append((mid, name, data))
            hgt = round(PAGE_W * ph / pw)
            bgs.append((mid, 0, 0, top, PAGE_W, top + hgt))
            pages.append({'pdf': data, 'idx': 0, 'w': pw, 'h': ph, 'rect': (0, top, PAGE_W, top + hgt),
                          'original_seite': orig})
            top += hgt
        page_h = max(MIN_PAGE_H, top + 4)
        pname = s.page_name
        old_h = u32(s.get(pname), 0x1a)
        s.set(pname, write_backgrounds(s.get(pname), bgs, page_h))
        s.set('note.note', s.get('note.note').replace(struct.pack('<II', PAGE_W, old_h),
                                                       struct.pack('<II', PAGE_W, page_h)))
        s.fix_note_hash()
        s.set('media/mediaInfo.dat', write_media_info(pdfs))
        import zipfile
        for mid, name, data in pdfs:
            zi = zipfile.ZipInfo('media/' + name, time.localtime()[:6]); zi.compress_type = 0
            idx = next(k for k, (i, _) in enumerate(s.entries) if i.filename == 'note.note')
            s.entries.insert(idx, (zi, data))
        return cls(s, pages)

    # -------------------------------------------------------------- Infos fuer Claude
    def info(self):
        out = []
        for n, p in enumerate(self.pages, 1):
            with pdfplumber.open(io.BytesIO(p['pdf'])) as pdf:
                pg = pdf.pages[p['idx']]
                tabs = []
                for t in sorted(pg.find_tables(), key=lambda t: -len(t.rows)):
                    tabs.append({'bbox': [round(v, 1) for v in t.bbox],
                                 'zellen': [[[round(v, 1) for v in c] if c else None for c in r.cells] for r in t.rows],
                                 'text': t.extract()})
                out.append({'seite': n, 'groesse_pt': [p['w'], p['h']], 'eingescannt': not pg.chars,
                            'text': (pg.extract_text() or '')[:3000], 'tabellen': tabs})
        return out

    def _cell(self, seite, zelle):
        p = self.pages[seite - 1]
        with pdfplumber.open(io.BytesIO(p['pdf'])) as pdf:
            tabs = sorted(pdf.pages[p['idx']].find_tables(), key=lambda t: -len(t.rows))
            ti, ri, ci = zelle
            return tabs[ti].rows[ri].cells[ci]

    # -------------------------------------------------------------- Textfeld setzen
    def place(self, page, seite, rect_pt, text, size=None, bold=False, color=None, align='mitte', deko=()):
        p = self.pages[seite - 1]
        l0, t0, r0, b0 = p['rect']
        sx, sy = (r0 - l0) / p['w'], (b0 - t0) / p['h']
        x0, top, x1, bot = (l0 + rect_pt[0] * sx, t0 + rect_pt[1] * sy, l0 + rect_pt[2] * sx, t0 + rect_pt[3] * sy)
        cell_w, cell_h = x1 - x0, bot - top
        inner = max(10.0, cell_w - 8)
        if size is None:                                   # Schriftregel
            size = 7.0
            while size > 5.0 and layout.text_width(text, size, bold) > inner:
                size -= 0.5
            if layout.text_width(text, size, bold) > inner:
                size = 7.0
        lines = layout.wrap(text, size, inner, bold)
        wrapped = '\n'.join(lines)
        l, t, r, b, _ = layout.fit(wrapped, size, 0, 0, bold=bold)
        bw, bh = r - l, b - t
        text_w, text_h = bw - layout.PAD_X, bh - layout.PAD_Y
        tx = x0 + 4 if align == 'links' else x0 + (cell_w - text_w) / 2
        ty = top + (cell_h - text_h) / 2
        left, top_ = tx - HALF_PAD_X, ty - HALF_PAD_Y
        tb = TPL_BOX.copy()
        tb.set_text(wrapped); tb.set_font_size(size)
        if bold:
            tb.add_span(TextBox.BOLD, 0, len(wrapped.encode('utf-16le')) // 2)
        for code in deko:                                  # Textformat: unterstrichen / durchgestrichen
            tb.add_span(code, 0, len(wrapped.encode('utf-16le')) // 2)
        if color:
            tb.set_color(color)
        tb.set_rect(left, top_, left + bw, top_ + bh)
        d = self.s.get(self.s.page_name)
        tb.set_page_size(u32(d, 0x16), u32(d, 0x1a))
        tb.renew_identity()
        page.objects.append([2, bytes(tb.rec)])
        return lines, size, bold, (left, top_, left + bw, top_ + bh)

    # -------------------------------------------------------------- Kreuz aus echten Stiftstrichen
    # Groessenregel: kleines Kaestchen (< 60 px) -> Kreuz 90 % der Kaestchengroesse (bleibt im Kaestchen);
    # groessere Zelle -> 55 % der kleineren Zellseite, hoechstens 90 px. Mittig, 90-Grad-Winkel.
    def cross_side(self, cell_w, cell_h):
        m = min(cell_w, cell_h)
        return m * 0.9 if m < 60 else min(90.0, m * 0.55)

    def place_cross(self, page, seite, rect_pt, side_px=None):
        import strokes
        p = self.pages[seite - 1]
        l0, t0, r0, b0 = p['rect']
        sx, sy = (r0 - l0) / p['w'], (b0 - t0) / p['h']
        cx = l0 + (rect_pt[0] + rect_pt[2]) / 2 * sx
        cy = t0 + (rect_pt[1] + rect_pt[3]) / 2 * sy
        side = side_px or self.cross_side((rect_pt[2] - rect_pt[0]) * sx, (rect_pt[3] - rect_pt[1]) * sy)
        d = self.s.get(self.s.page_name)
        for rec in strokes.cross(cx, cy, side, (u32(d, 0x16), u32(d, 0x1a))):
            page.objects.append([1, rec])
        self._has_strokes = True

    # -------------------------------------------------------------- weitere Stiftformen
    def _find_text(self, seite, text):
        """Rechteck (PDF-Punkte) der ersten Fundstelle von 'text' (ein oder mehrere Woerter)."""
        p = self.pages[seite - 1]
        want = text.split()
        with pdfplumber.open(io.BytesIO(p['pdf'])) as pdf:
            words = pdf.pages[p['idx']].extract_words()
        for k in range(len(words) - len(want) + 1):
            if [w['text'] for w in words[k:k + len(want)]] == want:
                ws = words[k:k + len(want)]
                return [min(w['x0'] for w in ws), min(w['top'] for w in ws),
                        max(w['x1'] for w in ws), max(w['bottom'] for w in ws)]
        raise ValueError(f'Text nicht gefunden auf Seite {seite}: {text!r}')

    def place_shape(self, page, seite, e):
        import strokes
        p = self.pages[seite - 1]
        l0, t0, r0, b0 = p['rect']
        sx, sy = (r0 - l0) / p['w'], (b0 - t0) / p['h']
        px = lambda x, y: (l0 + x * sx, t0 + y * sy)
        d = self.s.get(self.s.page_name)
        ps = (u32(d, 0x16), u32(d, 0x1a))
        if e.get('pfeil') is True and 'von' in e:
            recs = strokes.arrow(*px(*e['von']), *px(*e['nach']), page_size=ps)
        else:
            if 'suche' in e:
                rect = self._find_text(seite, e['suche'])
            else:
                rect = self._cell(seite, e['zelle']) if 'zelle' in e else e['rect']
            (l, t), (r, b) = px(rect[0], rect[1]), px(rect[2], rect[3])
            h = b - t
            if e.get('haken'):
                side = e.get('groesse') or self.cross_side(r - l, h)
                recs = strokes.check((l + r) / 2, (t + b) / 2, side, ps)
            elif e.get('unterstreichen'):
                recs = strokes.shape_underline(l, r, b + max(3.0, 0.08 * h), ps)
            elif e.get('durchstreichen'):
                recs = strokes.shape_underline(l, r, (t + b) / 2, ps)
            elif e.get('einkreisen'):
                recs = strokes.shape_circle_rect(l, t, r, b, page_size=ps)
            elif e.get('umrahmen'):
                recs = strokes.shape_box(l, t, r, b, page_size=ps)
            else:                                          # pfeil: Seite, von der er kommt
                side, gap = e['pfeil'], 10.0
                n = e.get('laenge', 120.0)
                cx, cy = (l + r) / 2, (t + b) / 2
                x1, y1, dx, dy = {'links': (l - gap, cy, -1, 0), 'rechts': (r + gap, cy, 1, 0),
                                  'oben': (cx, t - gap, 0, -1), 'unten': (cx, b + gap, 0, 1)}[side]
                recs = strokes.arrow(x1 + dx * n, y1 + dy * n, x1, y1, page_size=ps)
        for rec in recs:
            page.objects.append([1, rec])
        self._has_strokes = True

    # -------------------------------------------------------------- Textmarker
    def _marker_color(self, e):
        import strokes
        c = e.get('markerfarbe', 'orange')
        rgb = strokes.MARKER_FARBEN[c] if c in strokes.MARKER_FARBEN else int(c.lstrip('#'), 16)
        return rgb, e.get('deckkraft', 50) / 100

    def place_marker(self, page, seite, e):
        """Markierung einer PDF-Stelle (rect/zelle/suche). Breite = Hoehe der Stelle (suche: 1.1 x Worthoehe)."""
        import strokes
        p = self.pages[seite - 1]
        l0, t0, r0, b0 = p['rect']
        sx, sy = (r0 - l0) / p['w'], (b0 - t0) / p['h']
        rect = self._find_text(seite, e['suche']) if 'suche' in e else (
            self._cell(seite, e['zelle']) if 'zelle' in e else e['rect'])
        # Zelle oder Suchtreffer: jede Textzeile einzeln (Breite = 1.1 x Zeilenhoehe); rect: genau dieses Rechteck
        parts = self._text_lines(seite, rect) if ('suche' in e or 'zelle' in e) else [rect]
        d = self.s.get(self.s.page_name)
        rgb, op = self._marker_color(e)
        for pr in parts:
            l, t, r, b = l0 + pr[0] * sx, t0 + pr[1] * sy, l0 + pr[2] * sx, t0 + pr[3] * sy
            if pr is not rect or 'suche' in e:
                cy, h = (t + b) / 2, (b - t) * 1.1
                t, b = cy - h / 2, cy + h / 2
            for rec in strokes.highlight(l, t, r, b, rgb, op, (u32(d, 0x16), u32(d, 0x1a))):
                page.objects.append([1, rec])

    def _text_lines(self, seite, rect):
        """Textzeilen (PDF-Punkte) der Woerter innerhalb von rect, je Zeile vom ersten bis zum letzten Wort."""
        p = self.pages[seite - 1]
        with pdfplumber.open(io.BytesIO(p['pdf'])) as pdf:
            words = [w for w in pdf.pages[p['idx']].extract_words()
                     if w['x0'] >= rect[0] - 1 and w['x1'] <= rect[2] + 1 and w['top'] >= rect[1] - 1 and w['bottom'] <= rect[3] + 1]
        lines = []
        for w in sorted(words, key=lambda w: (round(w['top']), w['x0'])):
            if lines and abs(lines[-1][1] - w['top']) < 2:
                ln = lines[-1]
                lines[-1] = [min(ln[0], w['x0']), min(ln[1], w['top']), max(ln[2], w['x1']), max(ln[3], w['bottom'])]
            else:
                lines.append([w['x0'], w['top'], w['x1'], w['bottom']])
        return lines or [rect]

    def mark_textbox(self, page, placed, e):
        """Markierung des sichtbaren Texts eines eigenen Textfelds, ein Strich je Zeile.
        Textbreite mit Roboto gemessen (Samsungs Schrift), Ursprung 40.5 px rechts vom Feldrand,
        2 px ueber der Feldmitte (gemessen an Referenz-Korrekturen am Geraet). Breite = 0.85 x Zeilenhoehe."""
        import strokes
        lines, size, bold, (l, t, r, b) = placed
        lh = (b - t - layout.PAD_Y) / len(lines)
        y0 = t + layout.PAD_Y / 2 - 2
        d = self.s.get(self.s.page_name)
        rgb, op = self._marker_color(e)
        for i, ln in enumerate(lines):
            a, z = _ink(ln, size, bold)
            pad = MARKER_UEBERSTAND * 0.85 * lh                          # wie am Geraet gezeichnete Referenz-Markierungen
            x0, x1 = l + TEXT_X0 + a - pad, l + TEXT_X0 + z + pad
            cy = y0 + (i + 0.5) * lh
            for rec in strokes.highlight(x0, cy - 0.425 * lh, x1, cy + 0.425 * lh, rgb, op,
                                         (u32(d, 0x16), u32(d, 0x1a))):
                page.objects.append([1, rec])

    def fill(self, answers, out):
        import strokes
        page = Page(self.s.get(self.s.page_name))
        n_before = len(page.objects)
        ent = answers['eintraege']
        if any(e.get(k) for e in ent for k in SHAPES + ('kreuz', 'markieren')):
            need = (strokes.INK, strokes.MARKER) if any(e.get('markieren') for e in ent) else (strokes.INK,)
            strokes.ensure_pens(self.s, need)          # Stiftliste zuerst: Striche brauchen die Stift-IDs
        for e in ent:
            seite = e.get('seite', 1)
            if e.get('markieren') and 'text' not in e:
                self.place_marker(page, seite, e)
                continue
            if any(e.get(k) for k in SHAPES):
                self.place_shape(page, seite, e)
                continue
            rect = self._cell(seite, e['zelle']) if 'zelle' in e else e['rect']
            if e.get('kreuz'):
                self.place_cross(page, seite, rect, e.get('kreuz_groesse'))
                continue
            color = 0xFF000000 | int(e['farbe'].lstrip('#'), 16) if e.get('farbe') else None
            deko = [c for k, c in (('unterstrichen', TextBox.UNDERLINE), ('durchgestrichen', TextBox.STRIKE)) if e.get(k)]
            placed = self.place(page, seite, rect, e['text'], e.get('size'), e.get('bold', False), color,
                                e.get('align', 'mitte'), deko)
            if e.get('markieren'):
                self.mark_textbox(page, placed, e)
        if strokes.PEN_IDS[strokes.INK] != 1:             # eigene Stiftliste der Notiz: Stift-ID anpassen
            for o in page.objects[n_before:]:
                if o[0] == 1 and o[1][u32(o[1], 4) + 15] == 0x35:
                    o[1] = strokes.set_pen_id(o[1], strokes.PEN_IDS[strokes.INK])
        self.s.set(self.s.page_name, page.build())
        self.s.drop_render_cache()
        self.s.save(out)
        return out


def open_note(path):
    return PdfNote.from_sdocx(path) if str(path).lower().endswith('.sdocx') else PdfNote.from_pdf(path)


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    cmd, src = sys.argv[1], sys.argv[2]
    note = open_note(src)
    if cmd == 'info':
        print(json.dumps(note.info(), ensure_ascii=False, indent=1))
    elif cmd == 'fill':
        ans = json.loads(Path(sys.argv[3]).read_text(encoding='utf-8'))
        print('geschrieben:', note.fill(ans, sys.argv[4]))
