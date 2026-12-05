"""Selbsttest: prueft ohne Tablet, ob alle am Geraet bestaetigten Funktionen noch gueltige .sdocx erzeugen.

  python tools/selbsttest.py                 alle Tests, Bericht auf dem Bildschirm und in tests/selbsttest/bericht.txt
  python tools/selbsttest.py --referenz-neu  zusaetzlich tools/selbsttest_referenz.json neu schreiben
                                             (nur nach Tablet-Bestaetigung eines neuen Stands!)

Jede Funktion wird mit den vorhandenen Werkzeugen erzeugt (text_note.build, PdfNote.fill, strokes ...),
die Eingaben (JSON, PDF, Bilder) sind neutral und werden hier selbst erzeugt. Danach wird jede Datei geprueft:
  ZIP + Trailer, Hashes, Groessenfelder, Objektzahlen, Stiftliste, kein Render-Cache, Inhalt (Text,
  Formate, Kreuz-Geometrie) und Vergleich mit der Vorlage aus vorlagen/ (am Tablet funktionierend; nur
  gelesen, nichts davon wird gespeichert) sowie mit der Struktur-Referenz tools/selbsttest_referenz.json
  (aus den eigenen, neutralen Testdateien; enthaelt nur Namen-Muster, Zahlen und Groessen).
Handschrift-Formen H1-H20 sind unbestaetigt und werden NICHT geprueft.
Exit-Code 0 = alles OK, 1 = mindestens ein FEHLER.
"""
import hashlib, io, json, math, re, struct, sys, traceback, zipfile, zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
sys.stdout.reconfigure(encoding='utf-8')
from sdocx import Sdocx, Page, TextBox as T, set_media_id, u32, H
import layout, text_note, strokes
from pdf_note import PdfNote, read_backgrounds, PAGE_W
from PIL import Image, ImageDraw

ROOT = Path(__file__).parent.parent
V = ROOT / 'vorlagen'
OUT = ROOT / 'tests' / 'selbsttest'
REF_JSON = Path(__file__).parent / 'selbsttest_referenz.json'

u16 = lambda b, o: struct.unpack_from('<H', b, o)[0]
ulen = lambda s: len(s.encode('utf-16le')) // 2
argb = lambda h: 0xFF000000 | int(h.lstrip('#'), 16)
SCALE = PAGE_W / 595.0                       # A4-Testseite: PDF-Punkte -> Notiz-Pixel


# ================================================================ neutrale Eingaben

def make_pdf(path, n_pages):
    """Kleine Vektor-PDF (A4) mit Tabelle 5x3 und drei Ankreuz-Kaestchen je Seite."""
    objs = {1: b'<< /Type /Catalog /Pages 2 0 R >>', 3: b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>'}
    kids = []
    for k in range(n_pages):
        c = [b'0.6 w']
        x0, top, cols, rh, rows = 50, 742, [200, 150, 150], 30, 5
        xs = [x0]
        for w in cols:
            xs.append(xs[-1] + w)
        for r in range(rows + 1):
            c.append(b'%d %d m %d %d l S' % (xs[0], top - r * rh, xs[-1], top - r * rh))
        for x in xs:
            c.append(b'%d %d m %d %d l S' % (x, top, x, top - rows * rh))
        heads = [b'Frage', b'Antwort', b'Kreuz']
        for i, h in enumerate(heads):
            c.append(b'BT /F1 10 Tf %d %d Td (%s) Tj ET' % (xs[i] + 4, top - 20, h))
        for r in range(1, rows):
            c.append(b'BT /F1 10 Tf %d %d Td (Seite %d Zeile %d) Tj ET' % (xs[0] + 4, top - r * rh - 20, k + 1, r))
        # Kaestchen: 14 pt (klein), 20 pt (knapp ueber 60 px), 200x100 pt (gross, Kreuz begrenzt auf 90 px)
        for (bx, by, bw, bh) in ((60, 500, 14, 14), (120, 500, 20, 20), (200, 380, 200, 100)):
            c.append(b'%d %d %d %d re S' % (bx, 842 - by - bh, bw, bh))
        c.append(b'BT /F1 10 Tf 60 520 Td (Ankreuzen) Tj ET')
        stream = b'\n'.join(c)
        pid, cid = 4 + 2 * k, 5 + 2 * k
        objs[pid] = (b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents %d 0 R '
                     b'/Resources << /Font << /F1 3 0 R >> >> >>' % cid)
        objs[cid] = b'<< /Length %d >>\nstream\n' % len(stream) + stream + b'\nendstream'
        kids.append(b'%d 0 R' % pid)
    objs[2] = b'<< /Type /Pages /Kids [' + b' '.join(kids) + b'] /Count %d >>' % n_pages
    out, offs = bytearray(b'%PDF-1.4\n'), {}
    for i in sorted(objs):
        offs[i] = len(out)
        out += b'%d 0 obj\n' % i + objs[i] + b'\nendobj\n'
    xref = len(out)
    out += b'xref\n0 %d\n0000000000 65535 f \n' % (len(objs) + 1)
    for i in sorted(objs):
        out += b'%010d 00000 n \n' % offs[i]
    out += b'trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n' % (len(objs) + 1, xref)
    Path(path).write_bytes(bytes(out))
    return path


def make_image(path, color, fmt, size=(300, 200)):
    im = Image.new('RGB', size, color)
    d = ImageDraw.Draw(im)
    d.rectangle([8, 8, size[0] - 8, size[1] - 8], outline='white', width=6)
    d.line([8, 8, size[0] - 8, size[1] - 8], fill='white', width=6)
    im.save(path, fmt)
    return path


# ================================================================ Bericht

class Result:
    def __init__(self, tid, title):
        self.tid, self.title, self.checks = tid, title, []

    def check(self, name, ok, detail=''):
        self.checks.append((name, bool(ok), detail))
        return ok

    @property
    def ok(self):
        return bool(self.checks) and all(ok for _, ok, _ in self.checks)


# ================================================================ Lese-Hilfen

def char_spans(tb):
    p, n = tb._text_pos()
    q = p + 8 + 2 * n
    out = []
    cnt, q = u32(tb.rec, q), q + 4
    for _ in range(cnt):
        ssz, typ = u16(tb.rec, q), u16(tb.rec, q + 2)
        st, en = u32(tb.rec, q + 6), u32(tb.rec, q + 10)
        val = bytes(tb.rec[q + 18:q + 22]) if ssz >= 0x18 else None
        out.append((typ, st, en, val))
        q += ssz + 2
    return out


def para_spans(tb):
    q = tb._para_list()
    cnt, q, out = u32(tb.rec, q), q + 4, []
    for _ in range(cnt):
        ssz, typ = u16(tb.rec, q), u16(tb.rec, q + 2)
        out.append((typ, u32(tb.rec, q + 6), u32(tb.rec, q + 14)))
        q += ssz + 2
    return out


def stroke_points(rec):
    n = u16(rec, 0x9f)
    x, y = struct.unpack_from('<dd', rec, 0xa1)
    pts, o = [(x, y)], 0xb1
    sm = lambda v: -(v & 0x7fff) if v & 0x8000 else v
    for _ in range(n - 1):
        dx, dy = struct.unpack_from('<HH', rec, o); o += 4
        x, y = x + sm(dx) / 32, y + sm(dy) / 32
        pts.append((x, y))
    return pts, o


def pen_block(note):
    o = u32(note, 0)
    return note[o + 16:len(note) - 40]


def media_info(mi):
    n, o, out = u16(mi, 4), 6, []
    for _ in range(n):
        ln = u32(mi, o)
        ent = mi[o:o + 4 + ln]
        mid, nl = u32(ent, 4), u16(ent, 8)
        name = ent[10:10 + 2 * nl].decode('utf-16le')
        hx = ent[10 + 2 * nl:10 + 2 * nl + 64].decode()
        refs = u16(ent, 10 + 2 * nl + 64)
        out.append((mid, name, hx, refs))
        o += 4 + ln
    return out, mi[o:]


def cache_keys(d):
    head = u32(d, 0)
    p = d.find(b'\xfc\xfc\xfc\xff', 0, head)
    c = p + 8
    cnt, esz = u32(d, c), u16(d, c + 4)
    return [u32(d, c + 6 + k * esz) for k in range(cnt)]


def name_pattern(n):
    n = re.sub(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', '<uuid>', n)
    return re.sub(r'\d+', '#', n)


# ================================================================ allgemeine Pruefungen

def check_zip(r, path, tpl):
    raw = Path(path).read_bytes()
    e = raw.rfind(b'PK\x05\x06')
    r.check('ZIP: genau ein Endsatz (EOCD)', raw.count(b'PK\x05\x06') == 1)
    r.check('ZIP: 148-Byte-Trailer hinter dem EOCD', len(raw) - e - 22 == 148, f'{len(raw) - e - 22} Bytes')
    _, _, _, n1, n2, cd_size, cd_off, clen = struct.unpack_from('<IHHHHIIH', raw, e)
    r.check('ZIP: EOCD-Zahlen stimmen', n1 == n2 and cd_off + cd_size == e and clen == 0,
            f'n={n1}/{n2} cd={cd_off}+{cd_size} eocd={e}')
    try:
        z = zipfile.ZipFile(path)
        bad = z.testzip()
        r.check('ZIP: lesbar, alle CRCs korrekt', bad is None, bad or '')
    except Exception as ex:
        r.check('ZIP: lesbar, alle CRCs korrekt', False, repr(ex))
        return None
    infos = z.infolist()
    r.check('ZIP: Eintragszahl = Zentralverzeichnis', len(infos) == n1)
    lok = True
    for i in infos:
        lh = raw[i.header_offset:i.header_offset + 30]
        sig, ver, flag, meth = struct.unpack_from('<IHHH', lh)
        csz, usz, nl, xl = struct.unpack_from('<IIHH', lh, 18)
        want_flag = 0x0806 if meth == 8 else 0x0800
        if not (sig == 0x04034b50 and flag == i.flag_bits == want_flag and meth == i.compress_type
                and csz == i.compress_size and usz == i.file_size and xl == 0):
            lok = False
            r.check(f'ZIP: Kopf {i.filename}', False, f'flag={flag:#x} meth={meth}')
    r.check('ZIP: lokale Koepfe = Zentralverzeichnis (Flags 0x806/0x800, Groessen)', lok)
    stored_ok = all((i.compress_type == 0) == (i.filename.startswith('media/') and i.filename != 'media/mediaInfo.dat')
                    for i in infos)
    r.check('ZIP: Mediendateien ungepackt, Rest Deflate', stored_ok)
    names = [i.filename for i in infos]
    order = ['pageIdInfo.dat', '<page>', 'media/mediaInfo.dat'] + ['<media>'] * (len(names) - 5) + ['note.note', 'end_tag.bin']
    got = [('<page>' if n.endswith('.page') else '<media>' if n.startswith('media/') and n != 'media/mediaInfo.dat' else n)
           for n in names]
    r.check('ZIP: Reihenfolge pageIdInfo, Seite, mediaInfo, Medien, note.note, end_tag.bin', got == order, str(got))
    trailer = raw[e + 22:]
    end_tag = z.read('end_tag.bin')
    r.check('Trailer = end_tag.bin (ausser Zeitstempeln 72-87)',
            trailer[:72] == end_tag[:72] and trailer[88:] == end_tag[88:])
    r.check('Trailer = Trailer der Vorlage', trailer == tpl.trailer)
    return z


def check_note(r, s, tpl, strokes_expected):
    note, pid = s.get('note.note'), s.get('pageIdInfo.dat')
    r.check('Hash: note.note endet mit SHA-256 ueber den Rest', note[-32:] == H(note[:-32]))
    r.check('Hash: pageIdInfo.dat[0:32] = note.note-Hash', pid[:32] == note[-32:])
    r.check('Groesse: pageIdInfo.dat wie Vorlage', len(pid) == len(tpl.get('pageIdInfo.dat')), str(len(pid)))
    r.check('Groesse: note.note-Ende 02 00 00 00 02 00 00 00 + Hash',
            note[len(note) - 40:len(note) - 32] == b'\x02\x00\x00\x00\x02\x00\x00\x00')
    tnote = tpl.get('note.note')
    r.check('Vorlage: note.note-Kopf (0x04-0x0b) wie Vorlage', note[4:0x0b] == tnote[4:0x0b])
    # Stiftliste
    stift = Sdocx(V / 'stift.sdocx').get('note.note')
    pb = pen_block(note)
    if strokes_expected:
        r.check('Stiftliste: vorhanden und = Stiftliste der Stift-Vorlage', pb == pen_block(stift), f'{len(pb)} Bytes')
        r.check('Stiftliste: Kennzeichen 0x84 in note.note[0x0b] gesetzt', note[0x0b] & 0x84 == 0x84, hex(note[0x0b]))
    else:
        r.check('Stiftliste: leer wie in der Vorlage (keine Striche)', pb == pen_block(tnote), f'{len(pb)} Bytes')
        r.check('Stiftliste: Kennzeichen wie Vorlage', note[0x0b] == tnote[0x0b], hex(note[0x0b]))


def check_media(r, s, z):
    mi = s.get('media/mediaInfo.dat')
    r.check('mediaInfo: Kopf 0x157c und Ende EOFX', u32(mi, 0) == 0x157c and mi.endswith(b'EOFX'))
    try:
        ents, rest = media_info(mi)
    except Exception as ex:
        r.check('mediaInfo: lesbar', False, repr(ex)); return []
    r.check('Groesse: mediaInfo-Eintraege lueckenlos bis EOFX', rest == b'EOFX', rest[:8].hex())
    files = {i.filename[6:]: z.read(i.filename) for i in z.infolist()
             if i.filename.startswith('media/') and i.filename != 'media/mediaInfo.dat'}
    r.check('mediaInfo: Anzahl = Mediendateien im ZIP', len(ents) == len(files), f'{len(ents)} / {len(files)}')
    r.check('mediaInfo: jede Datei vorhanden, IDs eindeutig, Name beginnt mit ID@',
            all(n in files and n.startswith(f'{m}@') for m, n, _, _ in ents) and len({m for m, *_ in ents}) == len(ents))
    r.check('Hash: SHA-256 jeder Mediendatei stimmt', all(n in files and hashlib.sha256(files[n]).hexdigest() == hx
                                                          for _, n, hx, _ in ents))
    return ents


def check_page(r, s, tpl):
    d = s.get(s.page_name)
    td = tpl.get(tpl.page_name)
    head, layer = u32(d, 0), u32(d, 0)
    try:
        page = Page(d)
    except Exception as ex:
        r.check('Seite: Objektliste lesbar', False, repr(ex)); return None
    r.check('Groesse: Seitenende (Hashes + Fusszeile) 90 Bytes', len(page.tail) == 90, str(len(page.tail)))
    r.check('Groesse: Ebenenkopf-Groesse wie Vorlage', u32(d, layer + 4) == u32(td, u32(td, 0) + 4))
    r.check('Groesse: absoluter Ebenen-Verweis = Ebene + 20', u32(d, layer + 8) == layer + 20,
            f'{u32(d, layer + 8)} vs {layer + 20}')
    tl = u32(td, 0)
    r.check('Vorlage: Ebenenkopf wie Vorlage (ausser Verweis)',
            d[layer:layer + 8] == td[tl:tl + 8] and d[layer + 12:layer + 4 + u32(d, layer + 4)] ==
            td[tl + 12:tl + 4 + u32(td, tl + 4)])
    p, tp = d.find(b'\xfc\xfc\xfc\xff', 0, head), td.find(b'\xfc\xfc\xfc\xff', 0, tl)
    r.check('Vorlage: Seitenkopf wie Vorlage (ausser Groesse, Hoehe, Cache-Liste)',
            p == tp and d[4:0x1a] == td[4:0x1a] and d[0x1e:p] == td[0x1e:tp])
    r.check('Seite: Breite 1848', u32(d, 0x16) == PAGE_W, str(u32(d, 0x16)))
    w, h = u32(d, 0x16), u32(d, 0x1a)
    r.check('Groesse: note.note kennt die Seitengroesse', struct.pack('<II', w, h) in s.get('note.note'), f'{w}x{h}')
    objs_ok = all(u32(rec, 0) == len(rec) - 4 for _, rec in page.objects)
    r.check('Groesse: Groessenfeld jedes Objekts stimmt', objs_ok)
    old = {rec for _, rec in Page(td).objects}                 # unveraendert aus der Vorlage (App prueft sie nicht)
    r.check('Hash: Pruefsumme jedes neuen Objekts', all(rec[-32:] == H(rec[:-32]) for _, rec in page.objects
                                                         if rec not in old))
    r.check('Seite: Objekte kennen die Seitengroesse', all(struct.unpack_from('<II', rec, 0x75) == (w, h)
                                                         for _, rec in page.objects))
    # Render-Cache (laut Sdocx.drop_render_cache): nur wenn .spi-Dateien da sind, steht hinter fc fc fc ff die
    # Cache-Liste; Schluessel < 1000000 = Seitenbild (muss fehlen), 1000001 = Vorschaubild (darf bleiben).
    # Ohne .spi (PDF-Notiz) steht dort die Liste der PDF-Hintergruende.
    if any(i.filename.endswith('.spi') for i, _ in s.entries):
        keys = cache_keys(d)
        r.check('Render-Cache: kein Seitenbild-Eintrag (< 1000000) im Seitenkopf', all(k >= 1000000 for k in keys),
                str(keys))
    bad = [i.filename for i, _ in s.entries if re.match(r'media/\d+@page_(\d+)\.spi$', i.filename)
           and int(re.match(r'media/\d+@page_(\d+)\.spi$', i.filename).group(1)) < 1000000]
    r.check('Render-Cache: keine Seitenbild-Datei page_0xxxxxx.spi', not bad, ', '.join(bad))
    return page


def check_textbox(r, tb, label, text, size=None, spans=(), color=None, page_wh=None):
    try:
        got = tb.text
    except Exception as ex:
        r.check(f'{label}: Text-Unterblock lesbar', False, repr(ex)); return
    r.check(f'{label}: Text', got == text, repr(got))
    b3 = tb.b3
    r.check(f'{label}: Bloecke passen in den Datensatz', tb.b2 < b3 < len(tb.rec) - 32 and
            b3 + u32(tb.rec, b3) <= len(tb.rec), '')
    cs = char_spans(tb)
    n = ulen(text)
    if size is not None:
        sz = [struct.unpack('<f', v)[0] for t, s_, e_, v in cs if t == T.SIZE]
        r.check(f'{label}: Schriftgroesse {size}', sz and all(abs(x - size) < 1e-4 for x in sz[:1]), str(sz))
    for typ, s_, e_, *v in spans:
        hit = [c for c in cs if c[0] == typ and c[1] == s_ and c[2] == e_ and
               (not v or c[3] == (struct.pack('<f', v[0]) if typ == T.SIZE else struct.pack('<I', v[0])))]
        r.check(f'{label}: Format {typ} [{s_},{e_})', hit, str([c[:3] for c in cs]))
    if color is not None:
        col = [u32(v, 0) for t, s_, e_, v in cs if t == T.COLOR and s_ == 0]
        r.check(f'{label}: Farbe #{color & 0xFFFFFF:06X}', col and col[0] == color, str([hex(c) for c in col]))
    r.check(f'{label}: alle Formate innerhalb des Texts', all(0 <= c[1] <= c[2] <= n for c in cs))
    L, Tp, R, B = tb.rect
    r.check(f'{label}: Rechteck gueltig', L < R and Tp < B, str(tb.rect))


def check_strokes(r, recs, crosses):
    """crosses: [(cx, cy, side)] in Notiz-Pixeln, in Reihenfolge; je Kreuz zwei Striche."""
    tpl = strokes.TPL
    r.check('Striche: Anzahl = 2 je Kreuz', len(recs) == 2 * len(crosses), f'{len(recs)} / {2 * len(crosses)}')
    for k, rec in enumerate(recs):
        lab = f'Strich {k + 1}'
        ok = (len(rec) - u32(rec, 0x8d) == len(tpl) - u32(tpl, 0x8d) and
              len(rec) - u32(rec, 0x93) == len(tpl) - u32(tpl, 0x93))
        r.check(f'Groesse: {lab} Block-/Innengroesse (0x8d/0x93) passend', ok)
        r.check(f'{lab}: Kopf wie Stift-Vorlage (Stift-Typ)', rec[4:0x1c] == tpl[4:0x1c] and rec[0x14] == tpl[0x14])
        pts, o = stroke_points(rec)
        n = len(pts)
        o += 4 + 2 * (n - 1)                                   # Druck
        o += 4 + 2 * (n - 1)                                   # Zeit
        o += 4 + 2 * (n - 1)                                   # Neigung
        o += 4 + 2 * (n - 1)                                   # Ausrichtung
        r.check(f'{lab}: Standardstift #000000 Groesse 15 (Stiftdaten = Vorlage)', rec[o:-32] == strokes.PEN_TAIL)
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        bb = struct.unpack_from('<4d', rec, 0x48)
        r.check(f'{lab}: Begrenzung = Ausdehnung der Punkte',
                all(abs(a - b) < 1e-6 for a, b in zip(bb, (min(xs), min(ys), max(xs), max(ys)))))
        steps = [math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(pts, pts[1:])]
        r.check(f'{lab}: Punktabstand <= 3.1 px', max(steps) <= strokes.STEP_PX + 0.1, f'{max(steps):.2f}')
    for k, (cx, cy, side) in enumerate(crosses):
        a, b = recs[2 * k:2 * k + 2]
        (pa, _), (pb, _) = stroke_points(a), stroke_points(b)
        va = (pa[-1][0] - pa[0][0], pa[-1][1] - pa[0][1])
        vb = (pb[-1][0] - pb[0][0], pb[-1][1] - pb[0][1])
        la, lb = math.hypot(*va), math.hypot(*vb)
        ang = math.degrees(math.acos(max(-1, min(1, (va[0] * vb[0] + va[1] * vb[1]) / (la * lb)))))
        r.check(f'Kreuz {k + 1}: Winkel 90 Grad', abs(ang - 90) < 0.5, f'{ang:.2f}')
        r.check(f'Kreuz {k + 1}: Diagonalen 45 Grad', abs(abs(va[0]) - abs(va[1])) < 0.1 and abs(abs(vb[0]) - abs(vb[1])) < 0.1)
        got_side = (abs(va[0]) + abs(vb[0])) / 2
        r.check(f'Kreuz {k + 1}: Groesse {side:.1f} px (Groessenregel)', abs(got_side - side) < 0.2, f'{got_side:.2f}')
        mx = (pa[0][0] + pa[-1][0] + pb[0][0] + pb[-1][0]) / 4
        my = (pa[0][1] + pa[-1][1] + pb[0][1] + pb[-1][1]) / 4
        r.check(f'Kreuz {k + 1}: mittig', abs(mx - cx) < 0.2 and abs(my - cy) < 0.2, f'({mx:.1f},{my:.1f}) vs ({cx:.1f},{cy:.1f})')


def signature(s, z):
    """Struktur-Fingerabdruck ohne Inhalte (fuer tools/selbsttest_referenz.json)."""
    d = s.get(s.page_name)
    page = Page(d)
    sig = {
        'eintraege': [[name_pattern(i.filename), i.compress_type, i.flag_bits] for i in z.infolist()],
        'seitenkopf': u32(d, 0), 'seite_bytes': len(d), 'note_bytes': len(s.get('note.note')),
        'seitengroesse': [u32(d, 0x16), u32(d, 0x1a)],
        'objekte': [[t, len(rec)] for t, rec in page.objects],
        # Rechtecke (0.1 px) fangen Aenderungen an layout.py / Kreuz-Groessen, die sonst nur relativ geprueft werden
        'rechtecke': [[round(v, 1) for v in struct.unpack_from('<4d', rec, 0x48)] for t, rec in page.objects],
        'mediaInfo_eintraege': u16(s.get('media/mediaInfo.dat'), 4),
    }
    return sig


def compare_signature(r, tid, sig, ref):
    if ref == 'skip':
        return
    if ref is None:
        r.check('Referenz: Struktur-Referenz vorhanden', False, 'tools/selbsttest_referenz.json fehlt (--referenz-neu)')
        return
    want = ref.get(tid)
    if want is None:
        r.check('Referenz: Eintrag in selbsttest_referenz.json', False, 'fehlt (--referenz-neu)')
        return
    for k in want:
        r.check(f'Referenz: {k} wie bestaetigte Struktur', sig.get(k) == want[k],
                '' if sig.get(k) == want[k] else f'jetzt {sig.get(k)} / Referenz {want[k]}'[:300])


def common(r, path, tpl, strokes_expected, ref, tid):
    s = Sdocx(path)
    z = check_zip(r, path, tpl)
    if z is None:
        return s, None, None
    check_note(r, s, tpl, strokes_expected)
    ents = check_media(r, s, z)
    page = check_page(r, s, tpl)
    sig = signature(s, z) if page is not None else None
    if sig:
        compare_signature(r, tid, sig, ref)
    return s, page, sig


def obj_count(r, page, want):
    got = {}
    for t, _ in page.objects:
        got[t] = got.get(t, 0) + 1
    r.check('Objektzahl: ' + ', '.join(f'Typ {t}: {n}' for t, n in sorted(want.items())),
            got == {t: n for t, n in want.items() if n}, str(got))


# ================================================================ Testfaelle

RED, BLUE, GREEN, YELLOW, PURPLE = 0xFFFF3636, 0xFF3396FF, 0xFF2CB05F, 0xFFFFF400, 0xFFAE33FF


def t_textfelder(r, ref, tid):
    """Textfelder mit text_note.build: Groessen 5/7/10, mehrzeilig, Umbruch, Emoji."""
    felder = [
        {'text': 'Feld Groesse 7', 'x': 200, 'y': 300},
        {'text': 'Feld Groesse 5', 'x': 200, 'y': 450, 'size': 5},
        {'text': 'Feld Groesse 10', 'x': 200, 'y': 600, 'size': 10},
        {'text': 'Zeile eins\nZeile zwei', 'x': 200, 'y': 800},
        {'text': 'Ein langer Satz, der automatisch auf eine feste Breite umgebrochen wird.', 'x': 900, 'y': 300,
         'max_breite': 500},
        {'text': 'Emoji 😀 👍 ✅ und äöü ß €', 'x': 900, 'y': 700},
    ]
    path = OUT / f'{tid}_textfelder.sdocx'
    text_note.build({'textfelder': felder}, path)
    tpl = Sdocx(V / 'leer.sdocx')
    s, page, _ = common(r, path, tpl, False, ref, tid)
    if page is None:
        return
    obj_count(r, page, {2: len(felder)})
    for k, (f, tb) in enumerate(zip(felder, page.textboxes()), 1):
        size = f.get('size', 7)
        want = layout.fit(f['text'], size, f['x'], f['y'], max_width=f.get('max_breite'))
        check_textbox(r, tb, f'Feld {k}', want[4], size=size)
        r.check(f'Feld {k}: Groesse laut layout.fit (ohne blaue Markierung)',
                all(abs(a - b) < 0.01 for a, b in zip(tb.rect, want[:4])), str(tb.rect))


def t_textfelder_format(r, ref, tid):
    """Zeichenformate und Farben in Textfeldern (TextBox-API wie in text_note/pdf_note)."""
    tests = [
        ('fett', [(T.BOLD, 0, 4)], None, True),
        ('kursiv', [(T.ITALIC, 0, 6)], None, False),
        ('unterstrichen', [(T.UNDERLINE, 0, 13)], None, False),
        ('durchgestrichen', [(T.STRIKE, 0, 15)], None, False),
        ('markiert gelb', [(T.BACKGROUND, 0, 13, YELLOW)], None, False),
        ('markiert lila', [(T.BACKGROUND, 0, 13, PURPLE)], None, False),
        ('rot', [], RED, False), ('blau', [], BLUE, False), ('gruen', [], GREEN, False),
        ('normal FETT normal ROT', [(T.BOLD, 7, 11), (T.COLOR, 19, 22, RED)], None, False),
        ('alles: fett kursiv unterstrichen', [(T.BOLD, 0, 32), (T.ITALIC, 0, 32), (T.UNDERLINE, 0, 32)], None, True),
        ('Emoji 😀 mit Format', [(T.BOLD, 6, 8), (T.BACKGROUND, 0, 5, YELLOW)], BLUE, False),
    ]
    s = Sdocx(V / 'leer.sdocx')
    page = Page(s.get(s.page_name))
    d = s.get(s.page_name)
    pw, ph = u32(d, 0x16), u32(d, 0x1a)
    y = 300
    for text, spans, color, bold in tests:
        l, t, rr, b, w = layout.fit(text, 7.0, 300, y, bold=bold)
        tb = text_note.TPL_BOX.copy()
        tb.set_text(w); tb.set_font_size(7.0)
        if color:
            tb.set_color(color)
        for sp in spans:
            tb.add_span(*sp)
        tb.set_rect(l, t, rr, b); tb.set_page_size(pw, ph); tb.renew_identity()
        page.objects.append([2, bytes(tb.rec)])
        y = b + 20
    s.set(s.page_name, page.build())
    s.drop_render_cache()
    path = OUT / f'{tid}_textfelder_formate.sdocx'
    s.save(path)
    s2, page2, _ = common(r, path, Sdocx(V / 'leer.sdocx'), False, ref, tid)
    if page2 is None:
        return
    obj_count(r, page2, {2: len(tests)})
    for k, ((text, spans, color, bold), tb) in enumerate(zip(tests, page2.textboxes()), 1):
        check_textbox(r, tb, f'Feld {k} ({text})', text, size=7.0, spans=spans, color=color)


LERN = {'absaetze': [
    {'text': 'Testnotiz Ueberschrift', 'size': 12, 'bold': True, 'farbe': '#3396FF'},
    {'text': 'Normaler Absatz in Groesse 7.'},
    {'text': 'Wort markiert und fett, kursiv, unterstrichen', 'markiert': [[0, 4, '#FFF400']], 'fett': [[18, 22]],
     'kursiv': [[24, 30]], 'unterstrichen': [[32, 45]]},
    {'text': 'Durchgestrichen und rot', 'durchgestrichen': [[0, 15]], 'farbe': '#FF3636'},
    {'text': 'Punkt eins', 'liste': 'punkt'},
    {'text': 'Punkt zwei', 'liste': 'punkt'},
    {'text': 'Schritt eins', 'liste': 'nummer', 'nummer': 1},
    {'text': 'Schritt zwei', 'liste': 'nummer', 'nummer': 2},
    {'text': 'Aufgabe offen', 'liste': 'check'},
    {'text': 'Aufgabe erledigt', 'liste': 'check_erledigt'},
    {'text': 'Mittig ausgerichtet', 'ausrichtung': 'mitte'},
    {'text': 'Rechts ausgerichtet', 'ausrichtung': 'rechts'},
    {'text': 'Eingerueckt Stufe 1', 'einzug': 1},
    {'text': 'Eingerueckt Stufe 2 mit Punkt', 'einzug': 2, 'liste': 'punkt'},
    {'text': 'Emoji im Fliesstext 😀 ✅'},
    {'text': ''},
]}


def t_fliesstext(r, ref, tid):
    path = OUT / f'{tid}_fliesstext.sdocx'
    text_note.build(LERN, path)
    s, page, _ = common(r, path, Sdocx(V / 'leer.sdocx'), False, ref, tid)
    if page is None:
        return
    obj_count(r, page, {})
    try:
        body = s.body()
        got = body.text
    except Exception as ex:
        r.check('Fliesstext: lesbar', False, repr(ex)); return
    want = '\n'.join(a['text'] for a in LERN['absaetze'])
    r.check('Fliesstext: Text aller Absaetze', got == want, repr(got[:120]))
    r.check('Fliesstext: Absatzzahl', body.paragraph_count == len(LERN['absaetze']), str(body.paragraph_count))
    ps = para_spans(body)
    cs = char_spans(body)
    starts, pos = [], 0
    for a in LERN['absaetze']:
        starts.append(pos); pos += ulen(a['text']) + 1
    for i, a in enumerate(LERN['absaetze'][1:], 1):
        lab = f'Absatz {i + 1}'
        mine = [(t, v) for t, p, v in ps if p == i]
        al = {'links': T.LEFT, 'mitte': T.CENTER, 'rechts': T.RIGHT}[a.get('ausrichtung', 'links')]
        r.check(f'{lab}: Ausrichtung', (T.P_ALIGN, al) in mine, str(mine))
        if a.get('einzug'):
            r.check(f'{lab}: Einzug {a["einzug"]}', (T.P_INDENT, a['einzug']) in mine, str(mine))
        if a.get('liste'):
            art, wert = text_note.LISTEN[a['liste']]
            lst = [x for x in ps if x[0] == T.P_LIST and x[1] == i]
            r.check(f'{lab}: Liste {a["liste"]}', len(lst) == 1, str(lst))
            if lst:
                q = body._para_list() + 4
                for _ in range(ps.index(lst[0])):
                    q += u16(body.rec, q) + 2
                a_, b_ = u32(body.rec, q + 14), u32(body.rec, q + 18)
                r.check(f'{lab}: Listenart/-wert', (a_, b_) == (art, a.get('nummer', 1) if wert is None else wert),
                        f'{a_},{b_}')
        st = starts[i]
        n = ulen(a['text'])
        for key, code in (('fett', T.BOLD), ('kursiv', T.ITALIC), ('unterstrichen', T.UNDERLINE),
                          ('durchgestrichen', T.STRIKE)):
            for s_, e_ in a.get(key, []):
                r.check(f'{lab}: {key} [{s_},{e_})', any(c[0] == code and c[1] == st + s_ and c[2] == st + e_ for c in cs))
        for s_, e_, col in a.get('markiert', []):
            r.check(f'{lab}: markiert', any(c[0] == T.BACKGROUND and c[1] == st + s_ and c[2] == st + e_ and
                                            u32(c[3], 0) == argb(col) for c in cs))
        if a.get('farbe') and n:
            r.check(f'{lab}: Farbe', any(c[0] == T.COLOR and c[1] == st and u32(c[3], 0) == argb(a['farbe']) for c in cs))
    first = LERN['absaetze'][0]
    r.check('Absatz 1: Groesse 12, fett, Farbe', any(c[0] == T.SIZE and c[1] == 0 and
            abs(struct.unpack('<f', c[3])[0] - 12) < 1e-4 for c in cs) and
            any(c[0] == T.BOLD and c[1] == 0 for c in cs) and any(c[0] == T.COLOR and c[1] == 0 and
            u32(c[3], 0) == argb(first['farbe']) for c in cs))
    r.check('Fliesstext: alle Formate innerhalb des Texts', all(0 <= c[1] <= c[2] <= ulen(got) for c in cs))


def t_bilder_frei(r, ref, tid):
    png = make_image(OUT / f'{tid}_bild.png', (40, 110, 220), 'PNG')
    jpg = make_image(OUT / f'{tid}_bild.jpg', (220, 90, 40), 'JPEG')
    spec = {'absaetze': [{'text': 'Zwei freie Bilder'}],
            'bilder': [{'datei': str(png), 'x': 200, 'y': 300, 'breite': 600},
                       {'datei': str(jpg), 'x': 900, 'y': 300, 'breite': 300}]}
    path = OUT / f'{tid}_bilder_frei.sdocx'
    text_note.build(spec, path)
    s, page, _ = common(r, path, Sdocx(V / 'leer.sdocx'), False, ref, tid)
    if page is None:
        return
    obj_count(r, page, {3: 2})
    ents, _ = media_info(s.get('media/mediaInfo.dat'))
    r.check('Medien: 1 PNG + 1 JPG, je 1 Verwendung', sorted((n.rsplit('.', 1)[1], refs) for _, n, _, refs in ents)
            == [('jpg', 1), ('png', 1)], str(ents))
    want_data = {'png': Path(png).read_bytes(), 'jpg': Path(jpg).read_bytes()}
    r.check('Medien: Bilddaten unveraendert', all(s.get('media/' + n) == want_data[n.rsplit('.', 1)[1]] for _, n, _, _ in ents))
    for k, ((t, rec), b) in enumerate(zip(page.objects, spec['bilder']), 1):
        i = rec.find(b'\x06\x00\x3e\x00\x00\x00\x02\x00')
        mid = u32(rec, i + 8) if i >= 0 else None
        ext = Path(b['datei']).suffix[1:]
        r.check(f'Bild {k}: verweist auf die richtige Mediendatei', any(m == mid and n.endswith(ext) for m, n, _, _ in ents),
                str(mid))
        L, Tp, R, B = struct.unpack_from('<4d', rec, 0x48)
        r.check(f'Bild {k}: Position/Breite', abs(L - b['x']) < 0.01 and abs(Tp - b['y']) < 0.01 and abs(R - L - b['breite']) < 0.01)
        r.check(f'Bild {k}: Seitenverhaeltnis 3:2', abs((R - L) / (B - Tp) - 1.5) < 0.01)
        r.check(f'Bild {k}: freies Bild (Typ-Byte wie Vorlage)', rec[0x14] == text_note.TPL_IMAGE[0x14])


def t_bilder_verankert(r, ref, tid):
    """Verankertes Bild im Fliesstext (Vorlage mit Ankerbild, TextBox.add_embedded wie in Testrunde 8)."""
    tpl = Sdocx(V / 'bildervarianten.sdocx')
    s = Sdocx(V / 'bildervarianten.sdocx')
    s.drop_render_cache()
    png = make_image(OUT / f'{tid}_anker.png', (40, 160, 90), 'PNG')
    mid, name = s.add_media(Path(png).read_bytes(), 'png')
    b = s.body()
    n_emb0 = len(b.embedded_objects())
    tpl_emb = b.embedded_objects()[0]
    b.add_paragraphs([{'text': 'Testbild mit Anker, Text davor:'}, {'text': '￼'}, {'text': 'Text danach.'}])
    idx = b.text.rindex('￼')
    obj = bytearray(set_media_id(tpl_emb, mid))
    m = re.search(rb'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', obj)
    import uuid, random
    obj[m.start():m.end()] = str(uuid.uuid1(node=random.getrandbits(48) | 1 << 40)).encode()
    struct.pack_into('<I', obj, len(obj) - 8, idx)
    b.add_embedded(bytes(obj))
    s.set_body(b)
    s.media_addref(name, 1)
    path = OUT / f'{tid}_bild_verankert.sdocx'
    s.save(path)

    s2, page, _ = common(r, path, tpl, False, ref, tid)
    if page is None:
        return
    tpage = Page(tpl.get(tpl.page_name))
    obj_count(r, page, {3: sum(1 for t, _ in tpage.objects if t == 3)})
    body = s2.body()
    emb = body.embedded_objects()
    r.check('Anker: eingebettete Objekte +1', len(emb) == n_emb0 + 1, f'{len(emb)}')
    if emb:
        last = emb[-1]
        r.check('Anker: Zeichenposition = Platzhalter \\ufffc', u32(last, len(last) - 8) == idx and body.text[idx] == '￼')
        i = last.find(b'\x06\x00\x3e\x00\x00\x00\x02\x00')
        r.check('Anker: verweist auf die neue Bilddatei', i >= 0 and u32(last, i + 8) == mid)
        r.check('Anker: Groessenfeld stimmt', u32(last, 0) == len(last))
    ents, _ = media_info(s2.get('media/mediaInfo.dat'))
    r.check('Medien: neue Datei mit 1 Verwendung', any(n == name and refs == 1 for _, n, _, refs in ents))
    r.check('Fliesstext: Text danach vorhanden', body.text.endswith('￼\nText danach.'))


def cell_px(pn, seite, rect_pt):
    l0, t0, r0, b0 = pn.pages[seite - 1]['rect']
    p = pn.pages[seite - 1]
    sx, sy = (r0 - l0) / p['w'], (b0 - t0) / p['h']
    return l0 + rect_pt[0] * sx, t0 + rect_pt[1] * sy, l0 + rect_pt[2] * sx, t0 + rect_pt[3] * sy


def size_rule(w, h):
    """Groessenregel laut STATUS.md: Kaestchen < 60 px -> 90 %, sonst 55 % der kleineren Seite, max. 90 px."""
    m = min(w, h)
    return 0.9 * m if m < 60 else min(90.0, 0.55 * m)


TEXTE = ['kurz', 'mittellanger Text', 'ein sehr langer Antworttext, der nicht in eine Zeile der Zelle passt']


def pdf_case(r, ref, tid, src, n_pages, tpl_name, kreuze, label_src):
    answers = {'eintraege': []}
    for seite in range(1, n_pages + 1):
        for row, txt in enumerate(TEXTE, 1):
            answers['eintraege'].append({'seite': seite, 'zelle': [0, row, 1], 'text': txt})
        answers['eintraege'].append({'seite': seite, 'zelle': [0, 4, 1], 'text': 'fett rot', 'bold': True,
                                     'farbe': '#FF3636'})
    cross_specs = []
    if kreuze:
        for seite in range(1, n_pages + 1):
            for ent in ({'zelle': [0, 1, 2]}, {'rect': [60, 500, 74, 514]}, {'rect': [120, 500, 140, 520]},
                        {'rect': [200, 380, 400, 480]}):
                e = dict(ent, seite=seite, kreuz=True)
                answers['eintraege'].append(e)
                cross_specs.append(e)
    (OUT / f'{tid}_antworten.json').write_text(json.dumps(answers, ensure_ascii=False, indent=1), encoding='utf-8')
    pn = PdfNote.from_sdocx(src) if str(src).endswith('.sdocx') else PdfNote.from_pdf(src)
    n_bg0 = len(pn.pages)
    pre_objs = Page(pn.s.get(pn.s.page_name)).objects[:]
    path = OUT / f'{tid}_{label_src}.sdocx'
    pn.fill(answers, path)

    tpl = Sdocx(V / tpl_name)
    s, page, _ = common(r, path, tpl, bool(kreuze), ref, tid)
    if page is None:
        return
    d = s.get(s.page_name)
    bgs = read_backgrounds(d)
    r.check(f'PDF: {n_pages} Hintergrundseite(n)', len(bgs) == n_pages == n_bg0, str(bgs))
    ents, _ = media_info(s.get('media/mediaInfo.dat'))
    pdf_ids = {m for m, n, _, _ in ents if n.endswith('.pdf')}
    r.check('PDF: jede Hintergrundseite hat ihre PDF-Datei', all(b[0] in pdf_ids for b in bgs))
    top = 0
    ok = True
    for mid, pidx, l, t, rr, b in bgs:
        ok &= l == 0 and rr == PAGE_W and t == top and b > t
        top = b
    r.check('PDF: Seiten lueckenlos untereinander, volle Breite', ok)
    r.check('PDF: Seitenhoehe >= Inhalt und >= 5226', u32(d, 0x1a) >= max(top, 5226), str(u32(d, 0x1a)))
    if n_pages > 1:
        hc = _bg_list_end_total(d)
        r.check('PDF: Gesamthoehe hinter der Liste', hc == bgs[-1][5], str(hc))
    n_text = len([e for e in answers['eintraege'] if 'text' in e])
    n_pre = {t: sum(1 for x, _ in pre_objs if x == t) for t in (1, 2)}
    obj_count(r, page, {2: n_text + n_pre[2], 1: 2 * len(cross_specs) + n_pre[1]})
    new = page.objects[len(pre_objs):]
    tbs = [T(rec) for t, rec in new if t == 2]
    k = 0
    for e in answers['eintraege']:
        if 'text' not in e:
            continue
        tb = tbs[k]; k += 1
        cell = pn._cell(e['seite'], e['zelle'])
        x0, y0, x1, y1 = cell_px(pn, e['seite'], cell)
        txt = tb.text
        lab = f'S{e["seite"]} Zelle {e["zelle"]}'
        r.check(f'{lab}: Text (ggf. umgebrochen)', txt.replace('\n', ' ') == e['text'], repr(txt))
        sz = [struct.unpack('<f', c[3])[0] for c in char_spans(tb) if c[0] == T.SIZE]
        size = sz[0] if sz else None
        r.check(f'{lab}: Schrift 5-7', size is not None and 5 - 1e-4 <= size <= 7 + 1e-4, str(size))
        inner = max(10.0, (x1 - x0) - 8)
        widest = max(layout.text_width(line, size, e.get('bold', False)) for line in txt.split('\n'))
        r.check(f'{lab}: Text ragt nicht aus der Zelle', widest <= inner + 0.5, f'{widest:.1f} > {inner:.1f}')
        if '\n' in txt:
            r.check(f'{lab}: Umbruch nur bei Groesse 7', abs(size - 7) < 1e-4, str(size))
        L, Tp, R, B = tb.rect
        r.check(f'{lab}: mittig in der Zelle', abs((L + R) / 2 - (x0 + x1) / 2) < 1.0 and abs((Tp + B) / 2 - (y0 + y1) / 2) < 1.0,
                f'{(L + R) / 2:.1f},{(Tp + B) / 2:.1f}')
        if e.get('bold'):
            check_textbox(r, tb, lab, txt, spans=[(T.BOLD, 0, ulen(txt))], color=argb(e['farbe']))
    if kreuze:
        crosses, branches = [], []
        for e in cross_specs:
            rect = pn._cell(e['seite'], e['zelle']) if 'zelle' in e else e['rect']
            x0, y0, x1, y1 = cell_px(pn, e['seite'], rect)
            m = min(x1 - x0, y1 - y0)
            branches.append((round(m, 1), '90%' if m < 60 else 'max' if 0.55 * m > 90 else '55%'))
            crosses.append(((x0 + x1) / 2, (y0 + y1) / 2, size_rule(x1 - x0, y1 - y0)))
        r.check('Kreuze: Testfaelle decken alle Zweige der Groessenregel ab', {b for *_, b in branches} == {'90%', '55%', 'max'},
                str(branches))
        check_strokes(r, [rec for t, rec in new if t == 1], crosses)


def _bg_list_end_total(d):
    p = d.find(b'\xfc\xfc\xfc\xff', 0, u32(d, 0)) + 8
    n = u32(d, p)
    return u32(d, p + 4 + 22 + 24 * (n - 1))


def t_pdf1(r, ref, tid):
    pdf = make_pdf(OUT / f'{tid}_eine_seite.pdf', 1)
    pdf_case(r, ref, tid, pdf, 1, 'zwei_tabellen.sdocx', False, 'pdf_1seite')


def t_pdf2(r, ref, tid):
    pdf = make_pdf(OUT / f'{tid}_zwei_seiten.pdf', 2)
    pdf_case(r, ref, tid, pdf, 2, 'zwei_tabellen.sdocx', False, 'pdf_2seiten')


def t_kreuze(r, ref, tid):
    pdf = make_pdf(OUT / f'{tid}_kreuze.pdf', 2)
    pdf_case(r, ref, tid, pdf, 2, 'zwei_tabellen.sdocx', True, 'pdf_kreuze')


def t_pdf_aus_sdocx(r, ref, tid):
    """PDF-Notiz aus einer vorhandenen .sdocx weiter ausfuellen (Eingabe: neutrale Ausgabe von T06)."""
    src = OUT / 'T06_pdf_1seite.sdocx'
    if not src.exists():
        r.check('Eingabe T06 vorhanden', False, 'T06 lief nicht'); return
    pdf_case(r, ref, tid, src, 1, 'zwei_tabellen.sdocx', True, 'aus_sdocx')


TESTS = [
    ('T01', 'Textfelder: Text, Groessen 5/7/10, Umbruch, Emoji, passende Groesse', t_textfelder),
    ('T02', 'Textfelder: fett/kursiv/unterstrichen/durchgestrichen/markiert, Farben, Emoji', t_textfelder_format),
    ('T03', 'Fliesstext: Absaetze, Punkt-/Nummernlisten, Checklisten, Ausrichtung, Einzug', t_fliesstext),
    ('T04', 'Bilder frei (neue PNG + JPG)', t_bilder_frei),
    ('T05', 'Bild verankert im Fliesstext (neue PNG)', t_bilder_verankert),
    ('T06', 'PDF ausfuellen: 1 Seite (normale PDF), Schriftregel 7/5/Umbruch', t_pdf1),
    ('T07', 'PDF ausfuellen: 2 Seiten', t_pdf2),
    ('T08', 'Kreuze als Stiftstriche: Standardstift, #000000, 15, 90 Grad, Groessenregel', t_kreuze),
    ('T09', 'PDF ausfuellen aus vorhandener .sdocx (+ Kreuze)', t_pdf_aus_sdocx),
]


# ================================================================ Hauptprogramm

def main():
    new_ref = '--referenz-neu' in sys.argv
    OUT.mkdir(parents=True, exist_ok=True)
    for p in OUT.iterdir():
        if p.is_file():
            p.unlink()
    ref = json.loads(REF_JSON.read_text(encoding='utf-8')) if REF_JSON.exists() and not new_ref else None
    results, sigs = [], {}
    for tid, title, fn in TESTS:
        r = Result(tid, title)
        try:
            fn(r, 'skip' if new_ref else ref, tid)
        except Exception:
            r.check('Test lief ohne Ausnahme durch', False, traceback.format_exc().strip().splitlines()[-1])
            r.trace = traceback.format_exc()
        results.append(r)
        if new_ref:
            f = next(OUT.glob(f'{tid}_*.sdocx'), None)
            if f is not None:
                s = Sdocx(f)
                sigs[tid] = signature(s, zipfile.ZipFile(f))
    lines = ['Selbsttest Samsung Notes (.sdocx) - ohne Tablet', 'Handschrift-Formen H1-H20: unbestaetigt, nicht geprueft', '']
    for r in results:
        n_ok = sum(ok for _, ok, _ in r.checks)
        lines.append(f'[{r.tid}] {"OK    " if r.ok else "FEHLER"} {r.title}  ({n_ok}/{len(r.checks)} Pruefungen)')
        for name, ok, detail in r.checks:
            if not ok:
                lines.append(f'        FEHLER: {name}' + (f'  -> {detail}' if detail else ''))
        if getattr(r, 'trace', None):
            lines += ['        ' + l for l in r.trace.strip().splitlines()[-6:]]
    bad = [r for r in results if not r.ok]
    lines += ['', f'Ergebnis: {len(results) - len(bad)}/{len(results)} Tests OK' + ('' if not bad else
              ' - FEHLER in ' + ', '.join(r.tid for r in bad)), f'Dateien: {OUT}']
    if new_ref:
        if bad:
            lines.append('Referenz NICHT neu geschrieben (es gibt Fehler).')
        else:
            REF_JSON.write_text(json.dumps(sigs, indent=1), encoding='utf-8')
            lines.append(f'Referenz neu geschrieben: {REF_JSON}')
    report = '\n'.join(lines)
    print(report)
    (OUT / 'bericht.txt').write_text(report + '\n\n' + detail_report(results), encoding='utf-8')
    return 1 if bad else 0


def detail_report(results):
    out = ['Alle Pruefungen im Einzelnen:']
    for r in results:
        out.append(f'\n[{r.tid}] {r.title}')
        for name, ok, detail in r.checks:
            out.append(f'  {"OK    " if ok else "FEHLER"} {name}' + (f'  ({detail})' if detail and not ok else ''))
    return '\n'.join(out)


if __name__ == '__main__':
    sys.exit(main())
