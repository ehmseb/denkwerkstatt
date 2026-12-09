#!/usr/bin/env python3
"""End-to-End-Test der Denkwerkstatt ohne echte KI.

Prüft alle drei Verbindungsarten mit simulierten Antworten:
  A  Claude-Modus (window.claude wird nachgebildet), Datei-Import, Lesen, Schreiben, Darstellung
  B  Server-Modus über server.js mit Passwort und Modellwahl
  C  Direktmodus mit eigenem Schlüssel gegen einen OpenAI-kompatiblen Mock
  D  Textauswahl auf Touch-Geräten bei 390 px
  E  Antworten des Modells, die kein sauberes JSON sind
  F  Beschädigter oder alter Speicher im Browser
  G  Inhalt aus Modell, Datei und Speicher wird nie zu HTML
  H  Tauglich als Claude-Artefakt: nur erlaubte CDNs, keine Browser-Dialoge
  I  Einbau in eine Website (GymiMate) über window.DENKWERKSTATT
  J  Projekte: anlegen, wechseln, umbenennen, löschen, Übernahme alter Daten
  K  Lange Dokumente: Landkarte in Teilen, Abgleich mit Vorrang für Notizen
  L  Import, Markierungen und Daten für die KI
  M  Didaktik: erst selbst denken, Bearbeitetes bleibt, eigener Text ist geschützt

Vorbereitung (einmalig):
  cd tests && npm install
  pip install playwright python-docx && python -m playwright install chromium
Start:  python tests/e2e.py      (Exit-Code 0 = alles grün)
"""
import asyncio, json, os, re, socket, subprocess, sys, tempfile, time, urllib.parse, urllib.request, urllib.error
from pathlib import Path
from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parent.parent
LIB = ROOT / 'tests' / 'node_modules'
PAGE = (ROOT / 'public' / 'index.html').as_uri()
MOCK_PORT, SRV_PORT = 9999, 8787
FAILS = []

def check(name, cond, info=''):
    print(('  ok      ' if cond else '  FEHLER  ') + name + ('' if cond or not info else f'  [{info}]'))
    if not cond:
        FAILS.append(name)

STUB = r"""
window.__calls = [];
window.claude = { use: async (n) => {
  if (n === 'downloads') return { save: async (o) => { window.__dl = o; } };
  if (n !== 'sample') return null;
  return async (prompt) => {
    window.__calls.push(prompt);
    if (window.__failAt && prompt.includes('Landkarte') && window.__calls.filter(c => c.includes('Landkarte')).length === window.__failAt) throw new Error('Simulierter Abbruch');
    const d = JSON.parse(prompt.match(/DATEN:\n\n([\s\S]*)$/)[1]); let r;
    if (prompt.includes('Landkarte')) r = { abschnitte: d.abschnitte.map(a => ({ id: a.id, titel: 'Titel ' + a.id, linse: 'Linse für ' + a.id })), anstoesse: [{ id: d.abschnitte[0].id, art: 'Frage', text: 'Was meinst du <b>dazu</b>?', schritt: 'Notiere es.' }, { id: 'xx', art: 'Spannung', text: 'Global', schritt: '' }] };
    else if (prompt.includes('Kernpunkte formuliert')) r = { getroffen: ['Punkt A'], luecken: [{ id: (d.abschnitte[1] || d.abschnitte[0]).id, text: 'Lücke hier', schritt: 'Lies nach' }], lesarten: [], frage: 'Wie sicher bist du?' };
    else if (prompt.includes('Formuliere den Abschnitt')) r = { text: 'Entwurfstext aus Stichworten.', offen: 'Beispiel fehlt.' };
    else if (prompt.includes('drei deutlich verschiedene')) r = { varianten: [{ label: 'knapper', text: 'V1' }, { label: 'anschaulich', text: 'V2' }, { label: 'sachlich', text: 'V3' }] };
    else if (prompt.includes('kritische Kollegin')) r = { anstoesse: [{ id: d.abschnitte[0].id, art: 'Gegenargument', text: 'Gegen', schritt: 'S' }] };
    else r = { anstoesse: [{ id: 'gesamt', art: 'Lücke', text: 'Schluss fehlt', schritt: 'Ergänze' }] };
    return { text: '```json\n' + JSON.stringify(r) + '\n```' };
  };
} };
"""

def make_fixtures(d: Path):
    (d / 't.txt').write_text('Erster Absatz einer Textdatei,\nder über zwei Zeilen geht.\n\nZweiter Absatz.\n', encoding='utf-8')
    (d / 't.md').write_text('# Titel\n\nEin **fetter** Absatz mit [Link](https://x.ch) und Text.\n\n- Punkt eins\n- Punkt zwei\n\n## Zweiter Teil\n\nNoch ein Absatz.\n', encoding='utf-8')
    stream = 'BT /F1 14 Tf 72 760 Td (Einleitung) Tj 0 -40 Td (Erster Absatz im PDF mit etwas Text.) Tj 0 -40 Td (Zweiter Absatz im PDF.) Tj ET'
    objs = ['<< /Type /Catalog /Pages 2 0 R >>', '<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
            '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>',
            f'<< /Length {len(stream)} >>\nstream\n{stream}\nendstream', '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>']
    pdf, offs = '%PDF-1.4\n', []
    for i, o in enumerate(objs):
        offs.append(len(pdf)); pdf += f'{i + 1} 0 obj\n{o}\nendobj\n'
    x = len(pdf)
    pdf += f'xref\n0 {len(objs) + 1}\n0000000000 65535 f \n' + ''.join(f'{o:010d} 00000 n \n' for o in offs) + f'trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{x}\n%%EOF'
    (d / 't.pdf').write_bytes(pdf.encode('latin-1'))
    try:
        import docx
        doc = docx.Document(); doc.add_heading('Zellatmung', 1); doc.add_paragraph('Absatz im Word-Dokument.'); doc.add_paragraph('Punkt', style='List Bullet'); doc.save(d / 't.docx')
    except ImportError:
        print('  (python-docx fehlt, Word-Import wird übersprungen)')

async def new_ctx(browser, stub=False):
    ctx = await browser.new_context(viewport={'width': 1280, 'height': 900}, accept_downloads=True)
    async def route(r):
        u = r.request.url
        if 'pdfjs-dist' in u: await r.fulfill(path=LIB / 'pdfjs-dist' / 'build' / u.split('/')[-1], content_type='text/javascript')
        elif 'mammoth' in u: await r.fulfill(path=LIB / 'mammoth' / 'mammoth.browser.min.js', content_type='text/javascript')
        elif 'fonts.g' in u: await r.abort()
        else: await r.continue_()
    await ctx.route('**/*', route)
    if stub: await ctx.add_init_script(STUB)
    return ctx

def watch(pg):
    errs = []
    pg.on('pageerror', lambda e: errs.append(str(e)))
    return errs

async def test_claude(browser, fx: Path):
    print('A  Claude-Modus')
    ctx = await new_ctx(browser, stub=True); pg = await ctx.new_page(); errs = watch(pg)
    await pg.goto(PAGE); await pg.wait_for_timeout(1500)
    check('KI-Anzeige zeigt Claude', 'Claude' in await pg.text_content('#ai'))
    for w in (1280, 720, 400):
        await pg.set_viewport_size({'width': w, 'height': 900})
        check(f'kein seitliches Scrollen bei {w}px', await pg.evaluate('document.documentElement.scrollWidth') <= w)
    await pg.set_viewport_size({'width': 1280, 'height': 900})
    # Schreiben mit Beispielinhalt
    await pg.click('.seg [data-v=schreiben]')
    await pg.locator('[data-part] [data-act=draft]').nth(1).click(); await pg.wait_for_timeout(300)
    check('Absatz aus Stichworten', await pg.evaluate("document.querySelectorAll('textarea.prose')[1].value") == 'Entwurfstext aus Stichworten.')
    await pg.locator('[data-part] [data-act=variants]').nth(0).click(); await pg.wait_for_timeout(300)
    check('drei Varianten', await pg.locator('.note.var').count() == 3)
    await pg.locator('[data-act=usevar]').nth(1).click(); await pg.wait_for_timeout(200)
    check('Variante übernommen', await pg.evaluate("document.querySelectorAll('textarea.prose')[0].value") == 'V2')
    await pg.click('[data-act=review]'); await pg.wait_for_timeout(300)
    check('Text prüfen liefert Denkanstösse', await pg.locator('.note.prov').count() >= 1)
    await pg.click('[data-act=outline]'); await pg.wait_for_timeout(300)
    check('Gliederung prüfen, Anstoss zum Ganzen', 'Schluss fehlt' in await pg.text_content('#globalprov'))
    await pg.click('#dlbtn'); await pg.wait_for_timeout(200)
    check('Download als .md', (await pg.evaluate('window.__dl && window.__dl.filename') or '').endswith('.md'))
    # Import
    await pg.click('.seg [data-v=lesen]')
    for f in ('t.txt', 't.md', 't.pdf', 't.docx'):
        if not (fx / f).exists(): continue
        await pg.set_input_files('#file', str(fx / f)); await pg.wait_for_timeout(1200)
        n = await pg.locator('.sec[data-sec]').count()
        check(f'Import {f}', n >= 1 and 'geladen' in (await pg.text_content('#msg') or ''), f'{n} Abschnitte')
        if f == 't.pdf':
            check('PDF-Text gelesen', 'Erster Absatz im PDF' in await pg.inner_text('#doc'))
    # Lesen
    await pg.fill('#purpose', 'Ich will verstehen, wie das geht'); await pg.click('[data-act=map]'); await pg.wait_for_timeout(400)
    check('Landkarte mit Linsen', await pg.locator('.lens').count() >= 1)
    check('KI-Text wird nicht als HTML eingefügt', '&lt;b&gt;dazu' in await pg.inner_html('#app'))
    await pg.evaluate("()=>{const t=document.querySelector('.txt p').firstChild;const r=document.createRange();r.setStart(t,0);r.setEnd(t,8);const s=getSelection();s.removeAllRanges();s.addRange(r);}")
    await pg.wait_for_timeout(400)
    check('Markier-Leiste erscheint bei Auswahl', await pg.is_visible('#selbar'))
    await pg.click('[data-act=selmark]'); await pg.wait_for_timeout(200)
    check('Markierung gesetzt', await pg.locator('mark').count() >= 1)
    await pg.fill('#kern', ' '.join(['wort'] * 30)); await pg.click('[data-act=compare]'); await pg.wait_for_timeout(400)
    check('Abgleich zeigt Gut erfasst', 'Gut erfasst' in await pg.text_content('[data-margin=fazit]'))
    await pg.locator('[data-act=take]').first.click(); await pg.fill('#dlgta', 'meine Notiz'); await pg.click('#dlgok'); await pg.wait_for_timeout(200)
    check('Aufgreifen erzeugt Notiz', await pg.locator('.note.mine').count() >= 2)
    await pg.locator('[data-act=drop]').first.click(); await pg.click('#dlgok'); await pg.wait_for_timeout(200)
    check('Verwerfen markiert Anstoss', await pg.locator('.note.done').count() >= 2)
    # Export aus dem Lesemodus
    await pg.click('[data-act=dlread]'); await pg.wait_for_timeout(300)
    dl = await pg.evaluate('window.__dl') or {}
    md = dl.get('data') or ''
    check('Lese-Export als .md', (dl.get('filename') or '').startswith('notizen-') and dl['filename'].endswith('.md'), dl.get('filename'))
    check('Lese-Export enthält Leseziel, Kernpunkte, Abgleich und Notizen',
          all(x in md for x in ('# Lesenotizen', '**Leseziel:** Ich will verstehen', '## Meine Kernpunkte', 'wort wort', 'Gut erfasst', '- Punkt A', 'meine Notiz', '> ')), md[:300])
    check('Lese-Export hält verworfene Denkanstösse fest', 'verworfen' in md)
    await ctx.grant_permissions(['clipboard-read', 'clipboard-write'])
    await pg.click('[data-act=copyread]'); await pg.wait_for_timeout(300)
    check('Lese-Export kopiert', (await pg.evaluate('navigator.clipboard.readText()')).startswith('# Lesenotizen'))
    await pg.click('[data-act=level][data-v=stark]'); await pg.click('.seg [data-v=schreiben]')
    check('Stufe stark: keine Entwürfe und keine Varianten', await pg.locator('[data-act=draft]').count() == 0 and await pg.locator('[data-act=variants]').count() == 0)
    check('keine Skriptfehler', not errs, '; '.join(errs))
    await ctx.close()

SELECT = "()=>{const w=document.createTreeWalker(document.querySelector('#doc'),NodeFilter.SHOW_TEXT,{acceptNode:n=>n.parentElement.closest('.txt')&&!n.parentElement.closest('mark')&&n.length>=25?1:3});const t=w.nextNode();const r=document.createRange();r.setStart(t,0);r.setEnd(t,20);const s=getSelection();s.removeAllRanges();s.addRange(r);t.parentElement.dispatchEvent(new TouchEvent('touchend',{bubbles:true}));}"

async def test_touch(browser):
    print('D  Touch, 390 px')
    ctx = await browser.new_context(viewport={'width': 390, 'height': 844}, has_touch=True, is_mobile=True, device_scale_factor=1)
    await ctx.add_init_script(STUB); await ctx.route('**/fonts.g*/**', lambda r: r.abort())
    pg = await ctx.new_page(); errs = watch(pg)
    await pg.goto(PAGE); await pg.wait_for_timeout(1200)
    check('kein seitliches Scrollen bei 390px', await pg.evaluate('document.documentElement.scrollWidth') <= 390)
    marks = await pg.locator('mark').count()
    await pg.evaluate(SELECT); await pg.wait_for_timeout(400)
    check('Auswahlleiste nach touchend', await pg.is_visible('#selbar'))
    box = await pg.locator('#selbar').bounding_box(); hb = await pg.locator('[data-act=selmark]').bounding_box()
    check('Auswahlleiste im Bild, Knöpfe mindestens 44 px hoch', box and box['x'] >= 0 and box['x'] + box['width'] <= 390 and box['y'] + box['height'] <= 844 and hb['height'] >= 44, str(box))
    # Der Browser hebt die Auswahl beim Tippen auf die Leiste auf: Leiste bleibt mit der gemerkten Stelle
    await pg.locator('[data-act=selmark]').dispatch_event('pointerdown')
    await pg.evaluate('getSelection().removeAllRanges()'); await pg.wait_for_timeout(400)
    check('Leiste bleibt, wenn die Auswahl beim Tippen verschwindet', await pg.is_visible('#selbar'))
    await pg.tap('[data-act=selmark]'); await pg.wait_for_timeout(300)
    check('Markieren per Tippen', await pg.locator('mark').count() > marks and not await pg.is_visible('#selbar'))
    await pg.evaluate(SELECT); await pg.wait_for_timeout(400)
    await pg.locator('.dochead').dispatch_event('pointerdown')
    await pg.evaluate('getSelection().removeAllRanges()'); await pg.wait_for_timeout(400)
    check('Tippen daneben schliesst die Leiste', not await pg.is_visible('#selbar'))
    await pg.evaluate(SELECT); await pg.wait_for_timeout(400)
    await pg.locator('[data-act=selnote]').dispatch_event('pointerdown'); await pg.evaluate('getSelection().removeAllRanges()')
    await pg.tap('[data-act=selnote]'); await pg.fill('#dlgta', 'Notiz vom Handy'); await pg.tap('#dlgok'); await pg.wait_for_timeout(300)
    check('Notiz per Tippen', 'Notiz vom Handy' in await pg.inner_text('#app'))
    check('keine Skriptfehler', not errs, '; '.join(errs))
    await ctx.close()

def long_text():
    words = 'Zelle Membran Enzym Substrat Energie Molekül Reaktion Diffusion Gradient Protein'.split()
    out = []
    for k in range(12):
        out.append(f'# Kapitel {k + 1}')
        for j in range(6):
            out.append(f'Absatz {k + 1}.{j + 1}: ' + ' '.join(words[(i + j + k) % 10] for i in range(300)) + '.')
    return '\n\n'.join(out)

async def test_long(browser):
    print('K  Lange Dokumente')
    ctx = await new_ctx(browser, stub=True); pg = await ctx.new_page(); errs = watch(pg)
    await pg.goto(PAGE); await pg.wait_for_timeout(800)
    text = long_text()
    await pg.click('.tools [data-act=paste]'); await pg.fill('#dlgta', text); await pg.click('#dlgok'); await pg.wait_for_timeout(600)
    n = await pg.locator('.sec[data-sec]').count()
    await pg.fill('#purpose', 'Ich will den Aufbau verstehen'); await pg.evaluate('window.__calls = []')
    await pg.click('[data-act=map]'); await pg.wait_for_timeout(1200)
    calls = await pg.evaluate("window.__calls.filter(c => c.includes('Landkarte'))")
    check('Landkarte in mehreren Teilen', len(calls) >= 3, f'{len(calls)} Teile, {len(text)} Zeichen')
    check('jeder Teil unter 45 000 Zeichen', all(len(c) < 45000 for c in calls), str([len(c) for c in calls]))
    check('nichts gekürzt', not any('[…]' in c for c in calls))
    check('jeder Teil kennt seine Stelle im Ganzen', all('"teil":' in c and '"gliederung":' in c for c in calls))
    check('alle Abschnitte haben eine Linse', await pg.locator('.lens').count() == n, f'{await pg.locator(".lens").count()} von {n}')
    check('Meldung nennt die Teile', 'Teilen erstellt' in await pg.text_content('#msg'))
    # Abgleich: Abschnitt mit Notiz vollständig, übrige gekürzt
    sec = await pg.locator('.sec[data-sec]').nth(5).get_attribute('data-sec')
    full = await pg.evaluate(f"document.querySelector('[data-sec={sec}] .txt').innerText.replace(/\\s+/g, ' ').trim()")
    await pg.locator(f'[data-margin={sec}] [data-act=addnote]').click(); await pg.fill('#dlgta', 'wichtig'); await pg.click('#dlgok'); await pg.wait_for_timeout(200)
    await pg.fill('#kern', ' '.join(['wort'] * 30)); await pg.evaluate('window.__calls = []')
    await pg.click('[data-act=compare]'); await pg.wait_for_timeout(600)
    c = (await pg.evaluate('window.__calls'))[0]
    d = json.loads(c.split('DATEN:\n\n', 1)[1])
    mine = next(x for x in d['abschnitte'] if x['id'] == sec)
    check('Abgleich: Abschnitt mit Notiz vollständig', not mine['text'].endswith('[…]') and len(c) < 75000, f'{len(c)} Zeichen')
    check('Abgleich meldet die Kürzung', 'gekürzt' in await pg.text_content('#msg'))
    # Ein Teil schlägt fehl: Teilergebnis bleibt, Meldung sagt es
    await pg.evaluate('window.__calls = []; window.__failAt = 2')
    await pg.click('[data-act=map]'); await pg.wait_for_timeout(1000)
    check('Abbruch in Teil 2 wird gemeldet', 'unvollständig' in await pg.text_content('#msg'), await pg.text_content('#msg'))
    check('Landkarte bleibt nach Abbruch sichtbar', await pg.locator('.lens').count() > 0)
    check('keine Skriptfehler', not errs, '; '.join(errs))
    await ctx.close()

async def pj_names(pg):
    if not await pg.is_visible('#pjdlg'): await pg.click('#pjbtn'); await pg.wait_for_timeout(200)
    names = await pg.locator('#pjlist .nm b').all_text_contents()
    return names

async def test_projects(browser):
    print('J  Projekte')
    ctx = await new_ctx(browser, stub=True); pg = await ctx.new_page(); errs = watch(pg)
    # Übernahme eines früheren Einzelzustands
    await pg.goto(PAGE); await pg.wait_for_timeout(800)
    await pg.evaluate("""()=>{localStorage.clear();const s={v:1,mode:'lesen',level:'mittel',sample:false,doc:{title:'Alter Text',sections:[{id:'s1',head:'',text:'Ein alter Absatz.'}]},purpose:'',lens:'',map:{},notes:[],prov:[],cmp:null,kern:'',auto:false,focusPart:'',w:{titel:'',ziel:'',publikum:'',kern:'',parts:[{id:'p1',h:'',stich:'',text:''}],aiw:0,refl:''},variants:{}};localStorage.setItem('denkwerkstatt-v1',JSON.stringify(s));}""")
    await pg.reload(); await pg.wait_for_timeout(800)
    check('früherer Zustand wird erstes Projekt', 'Alter Text' in await pg.inner_text('#app') and await pg.evaluate("localStorage.getItem('denkwerkstatt-v1')") is None)
    check('Projektliste zeigt es', await pj_names(pg) == ['Alter Text'])
    await pg.click('#pjdlg [data-act=pjnew]'); await pg.wait_for_timeout(300)
    check('neues Projekt ist leer', await pg.is_visible('#drop') and not await pg.is_visible('#pjdlg'))
    await pg.click('.tools [data-act=paste]'); await pg.fill('#dlgta', 'Zweiter Text, erster Absatz.\n\nZweiter Absatz.'); await pg.click('#dlgok'); await pg.wait_for_timeout(400)
    await pg.fill('#purpose', 'Ziel im zweiten Projekt'); await pg.wait_for_timeout(500)
    check('zwei Projekte, das offene zuerst', await pj_names(pg) == ['Eingefügter Text', 'Alter Text'])
    await pg.click('#pjlist [data-act=pjopen]'); await pg.wait_for_timeout(300)
    check('Wechsel öffnet das andere Projekt', 'Ein alter Absatz' in await pg.inner_text('#app') and await pg.input_value('#purpose') == '')
    await pg.click('#pjbtn'); await pg.locator('#pjlist li').first.locator('[data-act=pjren]').click()
    await pg.fill('#dlgta', 'Mein <b>Projekt</b>'); await pg.click('#dlgok'); await pg.wait_for_timeout(200)
    check('Umbenennen über eigenen Dialog', (await pg.locator('#pjlist .nm b').first.text_content()) == 'Mein <b>Projekt</b>')
    await pg.click('#pjclose')
    await pg.reload(); await pg.wait_for_timeout(800)
    check('nach Neuladen bleiben Projekte und Name', await pj_names(pg) == ['Mein <b>Projekt</b>', 'Eingefügter Text'])
    await pg.click('#pjlist [data-act=pjopen]'); await pg.wait_for_timeout(300)
    check('Zustand pro Projekt gespeichert', await pg.input_value('#purpose') == 'Ziel im zweiten Projekt')
    await pg.click('#pjbtn'); await pg.locator('#pjlist li').first.locator('[data-act=pjdel]').click()
    check('Löschen fragt im eigenen Dialog', await pg.is_visible('#dlg') and 'lässt sich nicht' in await pg.text_content('#dlgp'))
    await pg.click('#dlgok'); await pg.wait_for_timeout(300)
    keys = await pg.evaluate("Object.keys(localStorage).filter(k=>k.startsWith('denkwerkstatt-v1-p-')).length")
    check('Löschen des offenen Projekts wechselt zum verbleibenden', await pj_names(pg) == ['Mein <b>Projekt</b>'] and keys == 1 and 'Ein alter Absatz' in await pg.inner_text('#app'))
    await pg.locator('#pjlist [data-act=pjdel]').click(); await pg.click('#dlgok'); await pg.wait_for_timeout(300)
    check('letztes Projekt löschen hinterlässt ein leeres', await pj_names(pg) == ['Ohne Titel'] and await pg.is_visible('#drop'))
    await pg.set_viewport_size({'width': 390, 'height': 844})
    check('Projektdialog ohne seitliches Scrollen bei 390px', await pg.evaluate("document.querySelector('#pjdlg').scrollWidth <= document.querySelector('#pjdlg').clientWidth"))
    check('keine Skriptfehler', not errs, '; '.join(errs))
    await ctx.close()

# ---------- E  Antworten, die kein sauberes JSON sind ----------

def claude_stub(answer_js):
    """window.claude nachbilden; answer_js ist ein JS-Ausdruck, der aus prompt die Antwort baut."""
    return "window.claude = { use: async (n) => n === 'sample' ? async (prompt) => ({ text: (" + answer_js + ") }) : null };"

async def test_antworten(browser):
    print('E  Antworten ohne sauberes JSON')
    ctx = await new_ctx(browser); pg = await ctx.new_page(); errs = watch(pg)
    await pg.goto(PAGE); await pg.wait_for_timeout(800)
    # So antworten echte Modelle: mit Codeblock, mit Text drumherum, mit } in einem Wert
    ok = await pg.evaluate("""() => [
      '```json\\n{"a":1}\\n```', '```\\n{"a":1}\\n```', 'Gern, hier ist die Antwort:\\n{"a":1}\\nViel Erfolg!',
      '  {"a":1}  ', 'Text {"a":"x}y"} Ende'
    ].map(t => { try { const r = parseJSON(t); return r.a === 1 || r.a === 'x}y'; } catch (e) { return false; } })""")
    check('lesbare Antworten trotz Codeblock oder Text drumherum', all(ok), str(ok))
    bad = await pg.evaluate("""() => ['', '   ', 'Leider kann ich das nicht.', '{"a":1', '```json\\n{"a":\\n```', null, undefined]
      .map(t => { try { parseJSON(t); return 'kein Fehler'; } catch (e) { return e && typeof e.message === 'string' && e.message.includes('nicht lesbar') ? 'ok' : String(e); } })""")
    check('unlesbare Antworten ergeben eine verständliche Meldung', all(x == 'ok' for x in bad), str(bad))
    await ctx.close()
    # Im Werkzeug: Eine unlesbare Antwort zerstört nichts
    ctx = await new_ctx(browser)
    await ctx.add_init_script(claude_stub("'Das kann ich leider nicht beantworten.'"))
    pg = await ctx.new_page(); errs = watch(pg)
    await pg.goto(PAGE); await pg.wait_for_timeout(800)
    before = await pg.locator('.lens').count()
    await pg.click('[data-act=map]'); await pg.wait_for_timeout(500)
    check('unlesbare Antwort: Meldung erscheint', 'nicht lesbar' in (await pg.text_content('#msg') or ''))
    check('unlesbare Antwort: bestehende Landkarte bleibt', before > 0 and await pg.locator('.lens').count() == before)
    b = pg.locator('[data-act=map]')
    check('unlesbare Antwort: Knopf wieder bereit', await b.is_enabled() and 'Denke nach' not in await b.text_content())
    check('keine Skriptfehler', not errs, '; '.join(errs))
    await ctx.close()

# ---------- F  Beschädigter oder alter Speicher ----------

async def test_speicher(browser):
    print('F  Beschädigter oder alter Speicher')
    faelle = {
        'kein JSON': 'kein json{',
        'null': 'null',
        'Liste statt Objekt': '[]',
        'alte Version': json.dumps({'v': 0, 'mode': 'lesen'}),
        'nur Version': json.dumps({'v': 1}),
        'Schreiben ohne Text-Teil': json.dumps({'v': 1, 'mode': 'schreiben', 'level': 'mittel'}),
        'Felder mit falschem Typ': json.dumps({'v': 1, 'mode': 'lesen', 'level': 'gibtsnicht', 'doc': None, 'notes': None, 'prov': {}, 'map': None, 'w': {'parts': None}}),
    }
    for name, raw in faelle.items():
        ctx = await new_ctx(browser, stub=True)
        await ctx.add_init_script('localStorage.setItem("denkwerkstatt-v1", ' + json.dumps(raw) + ')')
        pg = await ctx.new_page(); errs = watch(pg)
        await pg.goto(PAGE); await pg.wait_for_timeout(600)
        await pg.click('.seg [data-v=schreiben]'); await pg.wait_for_timeout(150)
        await pg.click('.seg [data-v=lesen]'); await pg.wait_for_timeout(150)
        usable = await pg.locator('#app > *').count() > 0 and await pg.locator('[data-act=map], #file, [data-act=paste]').count() > 0
        check(f'Speicher «{name}»: Werkzeug startet und bleibt bedienbar', usable and not errs, '; '.join(errs)[:200])
        await ctx.close()
    # Gültige Arbeit übersteht das Neuladen vollständig
    ctx = await new_ctx(browser, stub=True); pg = await ctx.new_page(); errs = watch(pg)
    await pg.goto(PAGE); await pg.wait_for_timeout(800)
    await pg.fill('#purpose', 'Mein eigenes Leseziel für den Test'); await pg.click('[data-act=map]'); await pg.wait_for_timeout(400)
    await pg.locator('[data-act=drop]').first.click(); await pg.fill('#dlgta', 'passt nicht'); await pg.click('#dlgok'); await pg.wait_for_timeout(150)
    await pg.fill('#kern', 'Meine Kernpunkte bleiben erhalten.')
    await pg.click('.seg [data-v=schreiben]'); await pg.click('[data-act=level][data-v=stark]')
    await pg.locator('textarea.prose').nth(1).fill('Mein eigener Absatz.'); await pg.wait_for_timeout(600)
    await pg.reload(); await pg.wait_for_timeout(800)
    kept = [await pg.locator('textarea.prose').nth(1).input_value() == 'Mein eigener Absatz.',
            await pg.get_attribute('[data-act=level][data-v=stark]', 'aria-pressed') == 'true']
    await pg.click('.seg [data-v=lesen]'); await pg.wait_for_timeout(200)
    kept += [await pg.input_value('#purpose') == 'Mein eigenes Leseziel für den Test', await pg.input_value('#kern') == 'Meine Kernpunkte bleiben erhalten.',
             await pg.locator('.lens').count() >= 1, 'passt nicht' in await pg.inner_text('#app')]
    check('Arbeit übersteht Neuladen: Text, Stufe, Leseziel, Kernpunkte, Landkarte, verworfener Anstoss', all(kept), str(kept))
    check('keine Skriptfehler', not errs, '; '.join(errs))
    await ctx.close()
    ctx = await new_ctx(browser, stub=True)
    await ctx.add_init_script('localStorage.setItem("denkwerkstatt-ki", "{kaputt")')
    pg = await ctx.new_page(); errs = watch(pg)
    await pg.goto(PAGE); await pg.wait_for_timeout(600)
    await pg.click('#ai'); await pg.wait_for_timeout(200)
    check('kaputte KI-Einstellungen: Dialog öffnet ohne Fehler', await pg.is_visible('#kidlg') and not errs, '; '.join(errs)[:200])
    await ctx.close()

# ---------- G  Fremder Inhalt wird nie zu HTML ----------

X = '<img src=x onerror="window.__xss=(window.__xss||0)+1"><svg onload="window.__xss=(window.__xss||0)+1"></svg>'
XID = 's1" onmouseover="window.__xss=1'

async def no_injection(pg, where):
    r = await pg.evaluate("""() => {
      const on = [...document.querySelectorAll('*')].flatMap(e => [...e.attributes].filter(a => /^on/i.test(a.name)).map(a => e.tagName + '[' + a.name + ']'));
      return { xss: window.__xss || 0, on, img: document.querySelectorAll('img[src="x"]').length, shown: document.body.innerText.includes('onerror=') };
    }""")
    check(f'{where}: kein eingeschleustes HTML', r['xss'] == 0 and not r['on'] and r['img'] == 0, str(r))
    check(f'{where}: Inhalt als Text sichtbar', r['shown'])

async def test_kein_html(browser):
    print('G  Fremder Inhalt wird nie zu HTML')
    # aus dem Modell
    ans = ("(() => { const d = JSON.parse(prompt.match(/DATEN:\\n\\n([\\s\\S]*)$/)[1]); const X = " + json.dumps(X) + ";"
           " if (prompt.includes('Landkarte')) return JSON.stringify({ abschnitte: d.abschnitte.map(a => ({ id: a.id, titel: X, linse: X })), anstoesse: [{ id: d.abschnitte[0].id, art: X, text: X, schritt: X }] });"
           " if (prompt.includes('Kernpunkte formuliert')) return JSON.stringify({ getroffen: [X], luecken: [{ id: d.abschnitte[0].id, text: X, schritt: X }], lesarten: [], frage: X });"
           " if (prompt.includes('drei deutlich verschiedene')) return JSON.stringify({ varianten: [{ label: X, text: X }] });"
           " return JSON.stringify({ anstoesse: [{ id: 'gesamt', art: X, text: X, schritt: X }] }); })()")
    ctx = await new_ctx(browser); await ctx.add_init_script(claude_stub(ans))
    pg = await ctx.new_page(); errs = watch(pg)
    await pg.goto(PAGE); await pg.wait_for_timeout(800)
    await pg.click('[data-act=map]'); await pg.wait_for_timeout(400)
    await pg.fill('#kern', ' '.join(['wort'] * 30)); await pg.click('[data-act=compare]'); await pg.wait_for_timeout(400)
    await no_injection(pg, 'Modell, Lesen')
    await pg.click('.seg [data-v=schreiben]')
    await pg.locator('[data-part] [data-act=variants]').nth(0).click(); await pg.wait_for_timeout(300)
    await pg.click('[data-act=review]'); await pg.wait_for_timeout(300)
    await no_injection(pg, 'Modell, Schreiben')
    check('keine Skriptfehler', not errs, '; '.join(errs))
    await ctx.close()
    # aus einer Datei: Name und Inhalt
    ctx = await new_ctx(browser, stub=True); pg = await ctx.new_page(); errs = watch(pg)
    await pg.goto(PAGE); await pg.wait_for_timeout(800)
    await pg.set_input_files('#file', {'name': X + '.txt', 'mimeType': 'text/plain', 'buffer': (X + '\n\nEin Absatz mit ' + X + ' mitten im Text.\n').encode()})
    await pg.wait_for_timeout(600)
    await no_injection(pg, 'Datei')
    check('keine Skriptfehler', not errs, '; '.join(errs))
    await ctx.close()
    # aus dem Speicher, auch in Attributen (ids)
    st = {'v': 1, 'mode': 'lesen', 'level': 'mittel', 'sample': False, 'doc': {'title': X, 'sections': [{'id': XID, 'head': X, 'text': 'Vorher ' + X + ' nachher.'}]},
          'purpose': X, 'lens': X, 'map': {XID: {'titel': X, 'linse': X}}, 'notes': [{'id': XID, 'sec': XID, 'quote': X, 'text': X}],
          'prov': [{'id': XID, 'mode': 'lesen', 'src': 'karte', 'sec': XID, 'art': X, 'text': X, 'schritt': X, 'status': 'verworfen', 'grund': X},
                   {'id': XID + '2', 'mode': 'schreiben', 'src': 'pruefen', 'sec': XID, 'art': X, 'text': X, 'schritt': X, 'status': 'offen', 'grund': ''}],
          'cmp': {'getroffen': [X], 'frage': X}, 'kern': X, 'auto': False, 'focusPart': '',
          'w': {'titel': X, 'ziel': X, 'publikum': X, 'kern': X, 'parts': [{'id': XID, 'h': X, 'stich': X, 'text': X}], 'aiw': 0, 'refl': X},
          'variants': {XID: {'items': [{'label': X, 'text': X}], 'base': '', 'range': None}}}
    ctx = await new_ctx(browser, stub=True)
    await ctx.add_init_script('localStorage.setItem("denkwerkstatt-v1", ' + json.dumps(json.dumps(st)) + ')')
    pg = await ctx.new_page(); errs = watch(pg)
    await pg.goto(PAGE); await pg.wait_for_timeout(800)
    await no_injection(pg, 'Speicher, Lesen')
    await pg.click('.seg [data-v=schreiben]'); await pg.wait_for_timeout(200)
    await no_injection(pg, 'Speicher, Schreiben')
    check('keine Skriptfehler', not errs, '; '.join(errs))
    await ctx.close()

# ---------- H  Tauglich als Claude-Artefakt ----------

CDN = ('cdnjs.cloudflare.com', 'cdn.jsdelivr.net', 'unpkg.com')

async def test_artefakt(browser, fx: Path):
    print('H  Tauglich als Claude-Artefakt')
    ctx = await browser.new_context(viewport={'width': 1280, 'height': 900})
    fremd = []
    async def route(r):
        u = urllib.parse.urlparse(r.request.url)
        if u.scheme in ('file', 'data', 'blob'): return await r.continue_()
        if u.hostname in CDN:
            if 'pdfjs-dist' in u.path: return await r.fulfill(path=LIB / 'pdfjs-dist' / 'build' / u.path.split('/')[-1], content_type='text/javascript')
            if 'mammoth' in u.path: return await r.fulfill(path=LIB / 'mammoth' / 'mammoth.browser.min.js', content_type='text/javascript')
            return await r.abort()
        fremd.append((r.request.resource_type, u.hostname)); await r.abort()   # wie die Sperre im Artefakt
    await ctx.route('**/*', route)
    await ctx.add_init_script(STUB + "window.__dlg = 0; ['alert','confirm','prompt'].forEach(n => { window[n] = () => { window.__dlg++; return null; }; });")
    pg = await ctx.new_page(); errs = watch(pg)
    dialogs = []
    pg.on('dialog', lambda d: (dialogs.append(d.type), asyncio.ensure_future(d.dismiss())))
    await pg.goto(PAGE); await pg.wait_for_timeout(1200)
    # die Wege, auf denen früher gern Browser-Dialoge sassen
    await pg.click('[data-act=map]'); await pg.wait_for_timeout(300)
    await pg.locator('[data-act=drop]').first.click(); await pg.click('#dlgok'); await pg.wait_for_timeout(150)
    await pg.locator('[data-act=delnote]').first.click(); await pg.wait_for_timeout(150)
    await pg.click('[data-act=reset]'); await pg.wait_for_timeout(200)
    await pg.set_input_files('#file', {'name': 'alt.doc', 'mimeType': 'application/msword', 'buffer': b'\xd0\xcf\x11\xe0'}); await pg.wait_for_timeout(300)
    check('alte .doc: Meldung im Werkzeug', '.docx' in (await pg.text_content('#msg') or ''))
    await pg.set_input_files('#file', str(fx / 't.pdf')); await pg.wait_for_timeout(1200)
    check('PDF-Import mit Bibliothek vom erlaubten CDN', 'Erster Absatz im PDF' in await pg.inner_text('#doc'))
    # «Neu beginnen» gibt es nur noch beim Beispielinhalt; sonst führen Projekte über eigene Dialoge
    await pg.click('#pjbtn'); await pg.locator('#pjlist [data-act=pjdel]').first.click(); await pg.wait_for_timeout(150)
    if await pg.is_visible('#dlg'): await pg.click('#dlgno')
    await pg.locator('#pjlist [data-act=pjren]').first.click(); await pg.click('#dlgno')
    await pg.click('#pjdlg [data-act=pjnew]'); await pg.wait_for_timeout(200)
    await pg.click('.seg [data-v=schreiben]'); await pg.wait_for_timeout(150)
    await pg.click('[data-act=addpart]'); await pg.locator('[data-act=delpart]').first.click(); await pg.wait_for_timeout(150)
    if await pg.is_visible('#dlg'): await pg.click('#dlgno')
    n = await pg.evaluate('window.__dlg')
    check('keine Browser-Dialoge (alert, confirm, prompt)', n == 0 and not dialogs, f'{n} {dialogs}')
    skripte = [h for t, h in fremd if t == 'script']
    anfragen = [h for t, h in fremd if t in ('fetch', 'xhr', 'websocket', 'eventsource', 'other')]
    check('Skripte nur von cdnjs, jsdelivr oder unpkg', not skripte, str(skripte))
    check('keine Anfragen an fremde Server im Claude-Modus', not anfragen, str(anfragen))
    check('gesperrte Schriften: Werkzeug läuft trotzdem ohne Skriptfehler', not errs, '; '.join(errs))
    await ctx.close()

# ---------- I  Einbau in eine Website (GymiMate) über window.DENKWERKSTATT ----------

SITE = 'https://gymi.test'

def gymi_answer(user):
    d = json.loads(user.split('DATEN:\n\n', 1)[1])
    if 'Landkarte' in user:
        return {'abschnitte': [{'id': a['id'], 'titel': 'Titel ' + a['id'], 'linse': 'Linse ' + a['id']} for a in d['abschnitte']],
                'anstoesse': [{'id': d['abschnitte'][0]['id'], 'art': 'Frage', 'text': 'Anstoss der Website', 'schritt': 'S'}]}
    return {'anstoesse': [{'id': 'gesamt', 'art': 'Frage', 'text': 'Anstoss der Website', 'schritt': 'S'}]}

async def gymi_page(browser, conf, store=None, status=200):
    """Bettet public/index.html in eine Seite von gymi.test ein, mit window.DENKWERKSTATT = conf.
    Gibt Seite, Liste der Anfragen an die Website und Skriptfehler zurück."""
    html = (ROOT / 'public' / 'index.html').read_text(encoding='utf-8')
    html = html.replace('<script>\n{', '<script>window.DENKWERKSTATT = ' + json.dumps(conf) + ';</script>\n<script>\n{', 1)
    ctx = await browser.new_context(viewport={'width': 1280, 'height': 900})
    calls = []
    async def route(r):
        u = urllib.parse.urlparse(r.request.url)
        if r.request.url.startswith(SITE + '/denkwerkstatt'): return await r.fulfill(body=html, content_type='text/html')
        if r.request.url.startswith(SITE):
            body = r.request.post_data
            calls.append({'path': u.path, 'headers': r.request.headers, 'body': json.loads(body) if body else None})
            if u.path == '/api/denkwerkstatt' and status == 200:
                return await r.fulfill(json={'text': json.dumps(gymi_answer(json.loads(body)['user']))})
            return await r.fulfill(status=status if u.path == '/api/denkwerkstatt' else 404, json={'error': 'nicht angemeldet'})
        await r.abort()
    await ctx.route('**/*', route)
    if store:
        await ctx.add_init_script(''.join(f'localStorage.setItem({json.dumps(k)}, {json.dumps(v)});' for k, v in store.items()))
    pg = await ctx.new_page(); errs = watch(pg)
    await pg.goto(SITE + '/denkwerkstatt'); await pg.wait_for_timeout(800)
    return ctx, pg, calls, errs

async def test_einbau(browser):
    print('I  Einbau in GymiMate (window.DENKWERKSTATT)')
    # endpoint, headers, kontext: Die Website bestimmt Weg, Anmeldung und Modell, nicht der Browser
    vorher = {'denkwerkstatt-ki': json.dumps({'conn': 'direct', 'sprov': 'anthropic', 'smodel': 'teures-modell'}), 'dw-key-server': 'altes-passwort'}
    conf = {'endpoint': '/api/denkwerkstatt', 'headers': {'x-gymi-token': 'sitzung-123'}, 'kontext': 'Die Person ist SchülerIn der 3. Klasse.'}
    ctx, pg, calls, errs = await gymi_page(browser, conf, store=vorher)
    check('Anzeige: KI über die Website', 'über die Website' in await pg.text_content('#ai'))
    await pg.click('#ai'); await pg.wait_for_timeout(200)
    check('kein Einstellungsdialog im Einbau', not await pg.is_visible('#kidlg'))
    await pg.click('[data-act=map]'); await pg.wait_for_timeout(500)
    api = [c for c in calls if c['path'] == '/api/denkwerkstatt']
    check('Landkarte über den Endpunkt der Website', len(api) == 1 and await pg.locator('.lens').count() >= 1, str([c['path'] for c in calls]))
    if api:
        h, b = api[0]['headers'], api[0]['body']
        check('eigene Header der Website mitgeschickt', h.get('x-gymi-token') == 'sitzung-123')
        check('keine Browser-Kennung an die Website (sie hat ihre eigene Anmeldung, und fremde Header stören CORS)', 'x-dw-client' not in h)
        check('kein altes Serverpasswort und keine Modellwahl aus dem Browser', 'x-app-password' not in h and 'provider' not in b and 'model' not in b, str(b.keys()))
        check('Anfrage im vereinbarten Format {task, system, user, fast}', b.get('task') == 'karte' and isinstance(b.get('fast'), bool) and 'DATEN:' in b.get('user', ''))
        check('kontext der Website im Systemprompt', 'SchülerIn der 3. Klasse' in b.get('system', '') and 'Lehrperson' not in b.get('system', ''))
    check('keine anderen Anfragen an die Website (etwa /api/config)', all(c['path'] == '/api/denkwerkstatt' for c in calls), str([c['path'] for c in calls]))
    check('keine Skriptfehler', not errs, '; '.join(errs))
    await ctx.close()
    # Anmeldung abgelaufen: Meldung passt zum Einbau, statt auf nicht vorhandene Einstellungen zu verweisen
    ctx, pg, calls, errs = await gymi_page(browser, conf, status=401)
    await pg.click('[data-act=map]'); await pg.wait_for_timeout(500)
    m = await pg.text_content('#msg') or ''
    check('abgelaufene Anmeldung: verständliche Meldung ohne Verweis auf KI-Einstellungen', 'angemeld' in m and 'Einstellungen' not in m and not await pg.is_visible('#kidlg'), m)
    check('keine Skriptfehler', not errs, '; '.join(errs))
    await ctx.close()
    # stufe: fest vorgegeben, auch gegen einen gespeicherten anderen Stand
    st = json.dumps({'v': 1, 'mode': 'schreiben', 'level': 'leicht'})
    ctx, pg, calls, errs = await gymi_page(browser, dict(conf, stufe='stark'), store={'denkwerkstatt-v1': st})
    check('stufe stark: Stufenwahl ausgeblendet', not await pg.is_visible('.seg[aria-label=Stufe]'))
    check('stufe stark: keine Entwürfe und keine Varianten', await pg.locator('[data-act=draft]').count() == 0 and await pg.locator('[data-act=variants]').count() == 0)
    await pg.locator('textarea.prose').nth(0).fill('Ein eigener Text mit genug Wörtern zum Prüfen.'); await pg.click('[data-act=review]'); await pg.wait_for_timeout(400)
    api = [c for c in calls if c['path'] == '/api/denkwerkstatt']
    check('stufe stark: Prompt verlangt sokratische Fragen', api and 'STUFE stark' in api[-1]['body']['system'])
    await ctx.close()
    ctx, pg, calls, errs = await gymi_page(browser, dict(conf, stufe='extrem'))
    check('ungültige stufe wird ignoriert, Stufenwahl bleibt', await pg.is_visible('.seg[aria-label=Stufe]') and not errs)
    await ctx.close()
    # modi: nur ein Modus
    for modus, gegen in (('lesen', 'schreiben'), ('schreiben', 'lesen')):
        ctx, pg, calls, errs = await gymi_page(browser, dict(conf, modi=[modus]), store={'denkwerkstatt-v1': json.dumps({'v': 1, 'mode': gegen})})
        sichtbar = await pg.locator('[data-act=map]').count() > 0 if modus == 'lesen' else await pg.locator('[data-act=review]').count() > 0
        check(f'modi [{modus}]: nur dieser Modus, Moduswahl ausgeblendet', sichtbar and not await pg.is_visible('.seg[aria-label=Modus]') and not errs, '; '.join(errs))
        await ctx.close()
    ctx, pg, calls, errs = await gymi_page(browser, dict(conf, modi=['lesn']))
    check('ungültiger Modus wird ignoriert, Moduswahl bleibt', await pg.is_visible('.seg[aria-label=Modus]') and await pg.locator('[data-act=map]').count() > 0 and not errs, '; '.join(errs))
    await ctx.close()
    # speicher: zwei Bausteine auf derselben Website stören sich nicht
    a = {'speicher': 'baustein-a'}; b = {'speicher': 'baustein-b'}
    ctx = await browser.new_context()
    async def site(r):
        if r.request.url.startswith(SITE + '/a') or r.request.url.startswith(SITE + '/b'):
            c = a if r.request.url.startswith(SITE + '/a') else b
            html = (ROOT / 'public' / 'index.html').read_text(encoding='utf-8').replace('<script>\n{', '<script>window.DENKWERKSTATT = ' + json.dumps(dict(conf, **c)) + ';</script>\n<script>\n{', 1)
            return await r.fulfill(body=html, content_type='text/html')
        await r.abort()
    await ctx.route('**/*', site)
    pg = await ctx.new_page(); errs = watch(pg)
    await pg.goto(SITE + '/a'); await pg.wait_for_timeout(500)
    await pg.fill('#purpose', 'Leseziel im Baustein A'); await pg.wait_for_timeout(600)
    await pg.goto(SITE + '/b'); await pg.wait_for_timeout(500)
    other = await pg.input_value('#purpose')
    await pg.goto(SITE + '/a'); await pg.wait_for_timeout(500)
    own = await pg.input_value('#purpose')
    keys = await pg.evaluate('Object.keys(localStorage).sort()')
    check('speicher: zwei Bausteine getrennt, keiner überschreibt den anderen', own == 'Leseziel im Baustein A' and other != own and 'denkwerkstatt-v1' not in keys, f'{other!r} {own!r} {keys}')
    check('keine Skriptfehler', not errs, '; '.join(errs))
    await ctx.close()

# ---------- L  Import und Daten für die KI ----------

def words_of(t):
    return re.findall(r'\w+', t)   # Satzzeichen zählen nicht: aus «Kapitel 1» wird absichtlich «Kapitel 1: …»

async def test_import_logik(browser):
    print('L  Import und Daten für die KI')
    ctx = await new_ctx(browser, stub=True); pg = await ctx.new_page(); errs = watch(pg)
    await pg.goto(PAGE); await pg.wait_for_timeout(800)
    split = lambda t: pg.evaluate('t => toSections(t)', t)
    def lost(src, secs):   # Wörter der Quelle, die in keinem Abschnitt mehr vorkommen (Reihenfolge egal, Anzahl zählt)
        out = {}
        for s in secs:
            for w in words_of(s['head'] + ' ' + s['text']): out[w] = out.get(w, 0) + 1
        miss = []
        for w in words_of(src):
            if out.get(w, 0): out[w] -= 1
            else: miss.append(w)
        return miss
    # Gliederung eines gewöhnlichen Texts mit Überschriften und Seitenzahlen
    src = 'Kapitel 1\n\nEinleitung\n\nErster Absatz mit Inhalt, der etwas länger ist.\n\n12\n\nZweiter Absatz, ebenfalls mit Inhalt.\n\n2. Methoden\n\nDritter Absatz über die Methoden.'
    secs = await split(src)
    check('Import: Überschrift ohne Text wird mit der nächsten zusammengelegt', secs and secs[0]['head'] == 'Kapitel 1: Einleitung', str(secs[:1]))
    check('Import: Seitenzahl allein fällt weg, sonst geht kein Wort verloren', lost(src, secs) == ['12'], str(lost(src, secs)))
    check('Import: nummerierte Überschrift beginnt einen Abschnitt', any(s['head'] == '2. Methoden' for s in secs))
    check('Import: Windows-Zeilenenden ergeben dieselbe Gliederung', await split(src.replace('\n', '\r\n')) == secs)
    check('Import: leerer Text ergibt keine Abschnitte', await split('  \n\n \n') == [])
    # sehr langer Text: höchstens 45 Abschnitte, eindeutige ids, kein Wort verloren
    for name, src in (('ohne Überschriften', '\n\n'.join(f'Absatz {i} ' + 'Wort ' * 60 + 'Ende.' for i in range(400))),
                      ('mit 120 Überschriften', '\n\n'.join(f'Teil {i}\n\nText zu Teil {i} mit einigen Wörtern.' for i in range(120)))):
        secs = await split(src)
        ids = [s['id'] for s in secs]
        check(f'Import {name}: höchstens 45 Abschnitte, eindeutige ids, kein Wort verloren',
              1 <= len(secs) <= 45 and len(set(ids)) == len(ids) and not lost(src, secs), f'{len(secs)} Abschnitte, fehlt: {lost(src, secs)[:5]}')
    check('keine Skriptfehler', not errs, '; '.join(errs))
    await ctx.close()

    # Markierungen: Sonderzeichen, über Absätze hinweg, überlappend, kurze Stellen
    text = 'Erster Absatz endet hier.\n\nZweiter Absatz mit A & B < C und "Zitat".\n\nDas ist stark und klar.'
    notes = [('n1', 'endet hier. Zweiter Absatz'), ('n2', 'A & B < C'), ('n3', 'stark und'), ('n4', 'ark'), ('n5', 'klar.'), ('n6', 'klar.')]
    st = {'v': 1, 'mode': 'lesen', 'level': 'mittel', 'doc': {'title': 'T', 'sections': [{'id': 's1', 'head': 'H', 'text': text}]},
          'notes': [{'id': i, 'sec': 's1', 'quote': q, 'text': ''} for i, q in notes]}
    ctx = await new_ctx(browser, stub=True)
    await ctx.add_init_script('localStorage.setItem("denkwerkstatt-v1", ' + json.dumps(json.dumps(st)) + ')')
    pg = await ctx.new_page(); errs = watch(pg)
    await pg.goto(PAGE); await pg.wait_for_timeout(800)
    paras = await pg.eval_on_selector_all('[data-sec=s1] .txt p', 'ps => ps.map(p => p.textContent)')
    check('Markierungen verändern den Text nicht', paras == text.split('\n\n'), str(paras))
    marks = await pg.eval_on_selector_all('[data-sec=s1] .txt mark', 'ms => ms.map(m => m.textContent)')
    check('Markierung mit Sonderzeichen', 'A & B < C' in marks, str(marks))
    check('Markierung über zwei Absätze', 'endet hier.' in marks and 'Zweiter Absatz' in marks, str(marks))
    check('keine verschachtelten Markierungen', await pg.locator('mark mark').count() == 0)
    # echter Weg: Auswahl mit der Maus über zwei Absätze, dann «Markieren»
    await pg.set_input_files('#file', {'name': 'z.txt', 'mimeType': 'text/plain', 'buffer': 'Ganz oben steht ein Satz.\n\nGanz unten steht noch einer.'.encode()}); await pg.wait_for_timeout(400)
    await pg.evaluate("""() => { const ps = document.querySelectorAll('.txt p'); const r = document.createRange();
      r.setStart(ps[0].firstChild, 10); r.setEnd(ps[1].firstChild, 10); const s = getSelection(); s.removeAllRanges(); s.addRange(r); }""")
    await pg.wait_for_timeout(400); await pg.click('[data-act=selmark]'); await pg.wait_for_timeout(300)
    marks = await pg.eval_on_selector_all('.txt mark', 'ms => ms.map(m => m.textContent)')
    check('Auswahl über zwei Absätze wird in beiden markiert', marks == ['steht ein Satz.', 'Ganz unten'], str(marks))
    check('keine Skriptfehler', not errs, '; '.join(errs))
    await ctx.close()

    # Denkanstösse in unsauberer Form: nichts geht verloren, nichts stürzt ab
    ans = ("(() => { const d = JSON.parse(prompt.match(/DATEN:\\n\\n([\\s\\S]*)$/)[1]);"
           " return JSON.stringify({ abschnitte: [{ id: 'gibtsnicht', titel: 'X' }, null, { id: d.abschnitte[0].id, titel: 42, linse: null }],"
           " anstoesse: [{ id: 'gibtsnicht', art: 'Frage', text: 'Anstoss ohne passende Stelle' }, { id: d.abschnitte[1].id, text: '' },"
           " { id: d.abschnitte[1].id, art: 7, text: 12345 }, null, 'nur Text', { id: d.abschnitte[2].id, art: 'Frage' }] }); })()")
    ctx = await new_ctx(browser); await ctx.add_init_script(claude_stub(ans))
    pg = await ctx.new_page(); errs = watch(pg)
    await pg.goto(PAGE); await pg.wait_for_timeout(800)
    await pg.click('[data-act=map]'); await pg.wait_for_timeout(500)
    check('Anstoss mit unbekannter Stelle landet unter «Zum Ganzen»', 'Anstoss ohne passende Stelle' in await pg.text_content('#globalprov'))
    check('Anstoss mit Zahl statt Text wird als Text gezeigt', '12345' in await pg.text_content('[data-margin=s2]'))
    check('Anstösse ohne Text werden weggelassen', await pg.locator('.note.prov:not(.done)').count() == 2, str(await pg.locator('.note.prov:not(.done)').count()))
    check('Titel als Zahl wird als Text gezeigt', '42' in await pg.inner_text('#sec-s1 h3'))
    check('keine Skriptfehler', not errs, '; '.join(errs))
    await ctx.close()

    # Langes Dokument im Abgleich: gekürzt wird nur Text, kein Abschnitt fällt weg (Landkarte in Teilen prüft Teil K)
    ctx = await new_ctx(browser, stub=True); pg = await ctx.new_page(); errs = watch(pg)
    await pg.goto(PAGE); await pg.wait_for_timeout(800)
    lang = '\n\n'.join(f'Abschnitt {i}. ' + ('Ein langer Satz mit vielen Wörtern. ' * 70) for i in range(40))
    await pg.set_input_files('#file', {'name': 'lang.txt', 'mimeType': 'text/plain', 'buffer': lang.encode()}); await pg.wait_for_timeout(600)
    n = await pg.locator('.sec[data-sec]').count()
    await pg.fill('#kern', ' '.join(['wort'] * 30)); await pg.click('[data-act=compare]'); await pg.wait_for_timeout(600)
    d = await pg.evaluate("JSON.parse(window.__calls.at(-1).match(/DATEN:\\n\\n([\\s\\S]*)$/)[1])")
    check('langes Dokument im Abgleich: jeder Abschnitt ist dabei', len(d['abschnitte']) == n, f'{len(d["abschnitte"])} von {n}')
    kurz = 'Kurzer Text.\n\nNoch ein Absatz mit Inhalt.'
    await pg.set_input_files('#file', {'name': 'kurz.txt', 'mimeType': 'text/plain', 'buffer': kurz.encode()}); await pg.wait_for_timeout(400)
    await pg.fill('#purpose', 'Ich will den kurzen Text verstehen'); await pg.click('[data-act=map]'); await pg.wait_for_timeout(400)
    d = await pg.evaluate("JSON.parse(window.__calls.at(-1).match(/DATEN:\\n\\n([\\s\\S]*)$/)[1])")
    check('kurzes Dokument: vollständig an die KI', '\n\n'.join(a['text'] for a in d['abschnitte']) == kurz)
    check('keine Skriptfehler', not errs, '; '.join(errs))
    await ctx.close()

# ---------- M  Didaktik: erst selbst denken, Bearbeitetes bleibt, eigener Text ist geschützt ----------

async def test_didaktik(browser):
    print('M  Didaktik und Schreibweg')
    ctx = await new_ctx(browser, stub=True); pg = await ctx.new_page(); errs = watch(pg)
    await pg.goto(PAGE); await pg.wait_for_timeout(800)
    n_calls = lambda: pg.evaluate('window.__calls.length')
    # Erst selbst denken: ohne eigenen Beitrag keine Anfrage an die KI
    n = await n_calls()
    await pg.fill('#purpose', ''); await pg.click('[data-act=map]'); await pg.wait_for_timeout(300)
    check('Stufe mittel: ohne Leseziel keine Landkarte, Hinweis an die Person', await n_calls() == n and 'Leseziel' in (await pg.text_content('#msg') or ''))
    await pg.fill('#kern', 'Nur zwei Sätze. Mehr nicht.'); await pg.click('[data-act=compare]'); await pg.wait_for_timeout(300)
    check('ohne eigene Kernpunkte kein Abgleich', await n_calls() == n and 'Kernpunkte' in (await pg.text_content('#msg') or ''))
    await pg.click('[data-act=level][data-v=leicht]'); await pg.fill('#purpose', ''); await pg.click('[data-act=map]'); await pg.wait_for_timeout(300)
    check('Stufe leicht: Landkarte auch ohne Leseziel', await n_calls() == n + 1)
    await pg.click('[data-act=level][data-v=mittel]')
    await pg.click('.seg [data-v=schreiben]'); await pg.wait_for_timeout(200)
    n = await n_calls()
    await pg.click('[data-part=pw3] [data-act=draft]'); await pg.wait_for_timeout(200)
    check('ohne eigene Stichworte kein Absatz', await n_calls() == n and 'Stichworten' in (await pg.text_content('#msg') or ''))
    await pg.click('[data-part=pw3] [data-act=variants]'); await pg.wait_for_timeout(200)
    check('ohne eigenen Text keine Varianten', await n_calls() == n)
    check('keine Skriptfehler', not errs, '; '.join(errs))
    await ctx.close()

    # Bearbeitete Denkanstösse bleiben, offene werden ersetzt
    ctx = await new_ctx(browser, stub=True); pg = await ctx.new_page(); errs = watch(pg)
    await pg.goto(PAGE); await pg.wait_for_timeout(800)
    await pg.locator('[data-margin=s2] [data-act=drop]').click(); await pg.fill('#dlgta', 'passt nicht zur Klasse'); await pg.click('#dlgok'); await pg.wait_for_timeout(150)
    await pg.locator('[data-margin=s3] [data-act=take]').click(); await pg.fill('#dlgta', 'Einstieg beim Bakterium'); await pg.click('#dlgok'); await pg.wait_for_timeout(150)
    await pg.click('[data-act=map]'); await pg.wait_for_timeout(400)
    txt = await pg.inner_text('#app')
    check('neue Landkarte: verworfener Anstoss bleibt mit Grund', 'passt nicht zur Klasse' in txt and await pg.locator('[data-margin=s2] .note.prov.done').count() == 1)
    check('neue Landkarte: aufgegriffener Anstoss bleibt, Notiz dazu auch', 'Einstieg beim Bakterium' in txt and await pg.locator('[data-margin=s3] .note.prov.done').count() == 1)
    check('neue Landkarte: offene Anstösse sind die neuen', await pg.locator('.note.prov:not(.done)').count() == 2)
    await pg.locator('[data-margin=s2] [data-act=undo]').click(); await pg.wait_for_timeout(150)
    check('Rückgängig macht den Anstoss wieder offen', await pg.locator('[data-margin=s2] .note.prov:not(.done) [data-act=take]').count() == 1)
    check('keine Skriptfehler', not errs, '; '.join(errs))
    await ctx.close()

    # Eigener Text ist geschützt
    ctx = await new_ctx(browser, stub=True); pg = await ctx.new_page(); errs = watch(pg)
    await pg.goto(PAGE); await pg.wait_for_timeout(800)
    await pg.click('.seg [data-v=schreiben]'); await pg.wait_for_timeout(200)
    own = await pg.input_value('#tx-pw1')
    await pg.click('[data-part=pw1] [data-act=draft]'); await pg.wait_for_timeout(300)
    check('Entwurf überschreibt eigenen Text nicht, sondern kommt als Vorschlag', await pg.input_value('#tx-pw1') == own and 'Entwurfstext aus Stichworten.' in await pg.text_content('[data-margin=pw1]'))
    await pg.click('[data-part=pw1] [data-act=closevar]') if await pg.locator('[data-part=pw1] [data-act=closevar]').count() else None
    satz = 'Die Waschmaschine läuft nur mit 30 Grad, und trotzdem ist der Fleck danach weg.'
    a = own.index(satz)
    await pg.evaluate('([a, b]) => { const t = document.querySelector("#tx-pw1"); t.focus(); t.setSelectionRange(a, b); }', [a, a + len(satz)])
    await pg.click('[data-part=pw1] [data-act=variants]'); await pg.wait_for_timeout(300)
    await pg.locator('[data-margin=pw1] [data-act=usevar]:not([data-how=append])').nth(1).click(); await pg.wait_for_timeout(200)
    check('Variante ersetzt nur die markierte Stelle', await pg.input_value('#tx-pw1') == own[:a] + 'V2' + own[a + len(satz):], (await pg.input_value('#tx-pw1'))[:120])
    await pg.click('[data-act=review]'); await pg.wait_for_timeout(300)
    stich = await pg.input_value('#st-pw1')
    await pg.locator('[data-margin=pw1] .note.prov:not(.done) [data-act=take]').first.click(); await pg.fill('#dlgta', 'Vorhersage zuerst'); await pg.click('#dlgok'); await pg.wait_for_timeout(200)
    check('Aufgreifen beim Schreiben ergänzt die eigenen Stichworte', await pg.input_value('#st-pw1') == stich.rstrip() + '\n- Vorhersage zuerst')
    await pg.click('[data-part=pw1] [data-act=delpart]'); await pg.wait_for_timeout(150)
    check('Abschnitt mit Inhalt: Rückfrage vor dem Löschen', await pg.is_visible('#dlg'))
    await pg.click('#dlgno'); await pg.wait_for_timeout(150)
    check('Abbrechen behält den Abschnitt', await pg.locator('[data-part=pw1]').count() == 1)
    check('keine Skriptfehler', not errs, '; '.join(errs))
    await ctx.close()

KEY = 'sk-test-SCHLUESSEL-0123456789abcdef'

async def direct_ctx(browser, state):
    """Direktmodus mit OpenAI; der Anbieter wird im Browser abgefangen. state['mode']: ok, fehler, weg, echo, still."""
    ctx = await new_ctx(browser)
    async def provider(r):
        state.setdefault('seen', []).append((r.request.url, dict(r.request.headers)))
        m = state.get('mode', 'ok')
        if m == 'weg': return await r.abort()
        if m == 'still': return  # Anfrage bleibt offen, der Anbieter schweigt
        if m == 'fehler': return await r.fulfill(status=500, content_type='application/json', body='{"error":{"message":"Der Dienst ist überlastet."}}')
        if m == 'echo': return await r.fulfill(status=401, content_type='application/json', body=json.dumps({'error': {'message': 'Incorrect API key provided: ' + KEY + '. Prüfe deinen Schlüssel.'}}))
        if r.request.url.endswith('/models'): return await r.fulfill(content_type='application/json', body='{"data":[{"id":"m"}]}')
        u = next(x['content'] for x in json.loads(r.request.post_data)['messages'] if x['role'] == 'user')
        d = json.loads(u.split('DATEN:\n\n', 1)[1])
        a = d.get('abschnitte') or [{'id': 'x'}]
        res = {'abschnitte': [{'id': x['id'], 'titel': 'T', 'linse': 'L'} for x in a], 'anstoesse': [{'id': a[0]['id'], 'art': 'Frage', 'text': 'Neuer Anstoss', 'schritt': 'S'}]}
        await r.fulfill(content_type='application/json', body=json.dumps({'choices': [{'message': {'content': json.dumps(res)}}]}))
    await ctx.route('https://api.openai.com/**', provider)
    return ctx

async def set_key(pg, remember):
    await pg.click('#ai'); await pg.wait_for_timeout(200)
    await pg.check('input[name=conn][value=direct]')
    await pg.select_option('#ki-prov', 'openai'); await pg.fill('#ki-key', KEY); await pg.fill('#ki-model', 'm')
    await (pg.check if remember else pg.uncheck)('#ki-remember')
    await pg.click('#ki-save'); await pg.wait_for_timeout(200)

async def test_fehler_schluessel(browser):
    print('N  Fehler mitten in der Arbeit, Umgang mit dem Schlüssel')
    state = {}
    ctx = await direct_ctx(browser, state); pg = await ctx.new_page(); errs = watch(pg)
    await pg.goto(PAGE); await pg.wait_for_timeout(800)
    await set_key(pg, False)
    await pg.click('.seg [data-v=schreiben]'); await pg.wait_for_timeout(200)
    await pg.click('[data-act=review]'); await pg.wait_for_timeout(400)
    vorher = await pg.locator('.note.prov').count()
    check('Prüfen klappt im Direktmodus', vorher >= 1 and any('api.openai.com' in u for u, _ in state['seen']))
    text = await pg.input_value('#tx-pw1')
    for mode, wort in (('fehler', 'überlastet'), ('weg', 'Keine Verbindung')):
        state['mode'] = mode
        await pg.click('[data-act=review]'); await pg.wait_for_timeout(400)
        b = pg.locator('[data-act=review]')
        check(f'Anbieter {mode}: verständliche Meldung', wort in (await pg.text_content('#msg') or ''), await pg.text_content('#msg'))
        check(f'Anbieter {mode}: Knopf wieder bereit', await b.is_enabled() and (await b.text_content()) == 'Text prüfen')
        check(f'Anbieter {mode}: eigener Text und bisherige Anstösse bleiben', await pg.input_value('#tx-pw1') == text and await pg.locator('.note.prov').count() == vorher)
    await pg.reload(); await pg.wait_for_timeout(600)
    check('nach Fehlern ist nach dem Neuladen nichts verloren', await pg.input_value('#tx-pw1') == text and await pg.locator('.note.prov').count() == vorher)
    state['mode'] = 'ok'
    await pg.click('[data-act=review]'); await pg.wait_for_timeout(400)
    check('nach dem Fehler klappt der nächste Versuch', 'Denkanstösse stehen am Rand' in (await pg.text_content('#msg') or ''))
    # Lesen: Fehler bei der Landkarte lässt Notizen und Landkarte stehen
    await pg.click('.seg [data-v=lesen]'); await pg.wait_for_timeout(200)
    linsen = await pg.locator('.lens').count(); ansicht = await pg.inner_text('#app')
    state['mode'] = 'fehler'; await pg.click('[data-act=map]'); await pg.wait_for_timeout(400)
    check('Landkarte scheitert: bisherige Landkarte und Notizen bleiben', linsen >= 1 and await pg.inner_text('#app') == ansicht)

    # Schlüssel
    hdr = [(u, h) for u, h in state['seen'] if KEY in json.dumps(h)]
    check('Schlüssel geht nur an den Anbieter', hdr and all(u.startswith('https://api.openai.com/') for u, _ in hdr))
    store = await pg.evaluate('JSON.stringify(Object.assign({}, localStorage))')
    check('ohne «merken»: Schlüssel nicht im dauerhaften Speicher', KEY not in store)
    state['mode'] = 'echo'; await pg.click('[data-act=map]'); await pg.wait_for_timeout(400)
    m = await pg.text_content('#msg') or ''
    check('Anbieter wiederholt den Schlüssel: Meldung zeigt ihn nicht', 'Fehler 401' in m and KEY not in m and KEY[:16] not in m, m)
    await pg.click('#ai'); await pg.click('#ki-test'); await pg.wait_for_timeout(500)
    m = await pg.text_content('#ki-status') or ''
    check('auch der Verbindungstest zeigt den Schlüssel nicht', '401' in m and KEY[:16] not in m, m)
    await pg.click('#ki-cancel'); state['mode'] = 'ok'
    async with pg.expect_download() as info:
        await pg.click('[data-act=dlread]')
    lese = Path(await (await info.value).path()).read_text(encoding='utf-8')
    await pg.click('.seg [data-v=schreiben]')
    async with pg.expect_download() as info:
        await pg.click('#dlbtn')
    schreib = Path(await (await info.value).path()).read_text(encoding='utf-8')
    check('Schlüssel steht in keinem Export', KEY not in lese and KEY not in schreib)
    neu = await ctx.new_page(); await neu.goto(PAGE); await neu.wait_for_timeout(600)
    check('ohne «merken»: neuer Tab kennt den Schlüssel nicht', 'einrichten' in (await neu.text_content('#ai') or ''))
    await neu.close()
    await set_key(pg, True)
    neu = await ctx.new_page(); await neu.goto(PAGE); await neu.wait_for_timeout(600)
    check('mit «merken»: neuer Tab ist bereit', (await neu.text_content('#ai') or '') == 'KI: m')
    await set_key(neu, False)
    check('«merken» abwählen entfernt den Schlüssel aus dem dauerhaften Speicher', KEY not in await neu.evaluate('JSON.stringify(Object.assign({}, localStorage))'))
    check('keine Skriptfehler', not errs, '; '.join(errs))
    await ctx.close()

NAMELESS = r"""() => [...document.querySelectorAll('button, input:not([type=hidden]):not([hidden]), textarea, select, [tabindex]:not([tabindex="-1"])')].filter(e => {
  if (!e.getClientRects().length || e.closest('[hidden]') || (e.closest('dialog') && !e.closest('dialog').open)) return false;
  const lab = (e.id && document.querySelector('label[for="' + e.id + '"]')) || e.closest('label');
  const by = e.getAttribute('aria-labelledby');
  const name = (e.getAttribute('aria-label') || (by && by.split(' ').map(i => (document.getElementById(i) || {}).textContent || '').join(' ')) || (lab && lab.textContent) || e.title || e.placeholder || (/^(BUTTON)$/.test(e.tagName) ? e.textContent : '') || '').trim();
  return !name;
}).map(e => e.outerHTML.slice(0, 90))"""

async def focus_in(pg, sel):
    return await pg.evaluate('s => !!document.activeElement && !!document.activeElement.closest(s)', sel)

async def test_tastatur(browser):
    print('O  Tastatur und Bedienbarkeit')
    ctx = await new_ctx(browser, stub=True); pg = await ctx.new_page(); errs = watch(pg)
    await pg.goto(PAGE); await pg.wait_for_timeout(800)
    # Jedes sichtbare Bedienelement hat einen Namen, in beiden Modi, mit Denkanstössen und offenen Dialogen
    await pg.click('.seg [data-v=schreiben]'); await pg.click('[data-act=review]'); await pg.wait_for_timeout(300)
    await pg.click('[data-part=pw1] [data-act=draft]'); await pg.wait_for_timeout(300)
    ohne = await pg.evaluate(NAMELESS)
    await pg.click('.seg [data-v=lesen]'); await pg.wait_for_timeout(200)
    ohne += await pg.evaluate(NAMELESS)
    await pg.click('#ai'); await pg.wait_for_timeout(200); ohne += await pg.evaluate(NAMELESS); await pg.keyboard.press('Escape')
    await pg.click('#pjbtn'); await pg.wait_for_timeout(200); ohne += await pg.evaluate(NAMELESS); await pg.keyboard.press('Escape')
    check('alle Bedienelemente haben einen Namen', not ohne, '; '.join(ohne[:4]))
    check('Umschalter melden ihren Zustand', await pg.get_attribute('.seg [data-v=lesen]', 'aria-pressed') == 'true' and await pg.get_attribute('.seg [data-v=schreiben]', 'aria-pressed') == 'false')

    # Dialoge: mit der Tastatur öffnen, Fokus bleibt drin, Esc schliesst, Fokus kehrt zurück
    for knopf, dlg in (('#ai', '#kidlg'), ('#pjbtn', '#pjdlg')):
        await pg.focus(knopf); await pg.keyboard.press('Enter'); await pg.wait_for_timeout(200)
        offen = await pg.evaluate(f"document.querySelector('{dlg}').open")
        drin = await focus_in(pg, dlg)
        for _ in range(30): await pg.keyboard.press('Tab')
        drin = drin and await focus_in(pg, dlg)
        await pg.keyboard.press('Escape'); await pg.wait_for_timeout(150)
        check(f'{dlg}: Enter öffnet, Fokus bleibt im Dialog, Esc schliesst', offen and drin and not await pg.evaluate(f"document.querySelector('{dlg}').open"))
        check(f'{dlg}: Fokus kehrt zum Knopf zurück', await pg.evaluate(f"document.activeElement === document.querySelector('{knopf}')"))

    # Rückfrage-Dialog: Esc bricht ab, ohne etwas zu ändern, und der nächste Aufruf klappt
    await pg.click('[data-act=map]'); await pg.wait_for_timeout(300)
    drop = pg.locator('.note.prov:not(.done) [data-act=drop]').first
    offen_vorher = await pg.locator('.note.prov:not(.done)').count()
    await drop.focus(); await pg.keyboard.press('Enter'); await pg.wait_for_timeout(150)
    check('Verwerfen: Eingabefeld hat den Fokus', await pg.evaluate("document.activeElement && document.activeElement.id === 'dlgta'"))
    await pg.keyboard.type('nur getippt'); await pg.keyboard.press('Escape'); await pg.wait_for_timeout(150)
    check('Esc im Rückfrage-Dialog ändert nichts', not await pg.is_visible('#dlg') and await pg.locator('.note.prov:not(.done)').count() == offen_vorher and 'nur getippt' not in await pg.inner_text('#app'))
    await pg.locator('.note.prov:not(.done) [data-act=drop]').first.click(); await pg.fill('#dlgta', 'mit Grund'); await pg.keyboard.press('Tab'); await pg.keyboard.press('Tab'); await pg.keyboard.press('Enter'); await pg.wait_for_timeout(150)
    check('danach klappt Verwerfen mit Tab und Enter', 'mit Grund' in await pg.inner_text('#app') and await pg.locator('.note.prov:not(.done)').count() == offen_vorher - 1)
    # Datei öffnen geht auch ohne Maus
    await pg.click('.brand h1')  # Startpunkt für Tab: oben auf der Seite
    erreicht = False
    for _ in range(12):
        await pg.keyboard.press('Tab')
        if await pg.evaluate("(document.activeElement.textContent || '').trim() === 'Datei öffnen'"):
            erreicht = True; break
    check('«Datei öffnen» ist mit Tab erreichbar', erreicht)
    if erreicht:
        # Listener früh anmelden: expect_file_chooser schaltet das Abfangen erst beim Warten ein und verpasst die Auswahl manchmal
        wahl = []; pg.on('filechooser', lambda f: wahl.append(f)); await pg.wait_for_timeout(100)
        await pg.keyboard.press('Enter')
        for _ in range(30):
            if wahl: break
            await pg.wait_for_timeout(100)
        if wahl:
            await wahl[0].set_files({'name': 'tast.txt', 'mimeType': 'text/plain', 'buffer': 'Mit der Tastatur geöffnet.\n\nZweiter Absatz.'.encode()})
            await pg.wait_for_timeout(400)
        check('«Datei öffnen» mit Enter öffnet die Dateiauswahl', bool(wahl) and 'Mit der Tastatur geöffnet.' in await pg.inner_text('#app'))

    check('keine Skriptfehler', not errs, '; '.join(errs))
    await ctx.close()

async def test_zeitlimit(browser):
    print('P  Anbieter schweigt (Zeitlimit im Browser)')
    state = {}
    ctx = await direct_ctx(browser, state); pg = await ctx.new_page(); errs = watch(pg)
    await pg.clock.install()
    await pg.goto(PAGE); await pg.wait_for_timeout(800)
    await set_key(pg, False)
    await pg.click('.seg [data-v=schreiben]'); await pg.wait_for_timeout(200)
    text = await pg.input_value('#tx-pw1'); b = pg.locator('[data-act=review]')
    state['mode'] = 'still'
    await b.click(); await pg.wait_for_timeout(200)
    await pg.clock.fast_forward('02:00')  # gute Modelle brauchen für lange Texte oft über eine Minute
    await pg.wait_for_timeout(200)
    check('nach 2 Minuten wird noch gewartet', not await b.is_enabled() and 'nicht rechtzeitig' not in (await pg.text_content('#msg') or ''))
    await pg.clock.fast_forward('01:30'); await pg.wait_for_timeout(300)
    check('nach 3½ Minuten: verständliche Meldung', 'nicht rechtzeitig geantwortet' in (await pg.text_content('#msg') or ''), await pg.text_content('#msg'))
    check('Knopf wieder bereit, eigener Text unverändert', await b.is_enabled() and (await b.text_content()) == 'Text prüfen' and await pg.input_value('#tx-pw1') == text)
    state['mode'] = 'ok'
    await b.click(); await pg.wait_for_timeout(400)
    check('der nächste Versuch klappt', 'Denkanstösse stehen am Rand' in (await pg.text_content('#msg') or ''))
    check('keine Skriptfehler', not errs, '; '.join(errs))
    await ctx.close()

def http(path, data=None, headers=None):
    req = urllib.request.Request(f'http://localhost:{SRV_PORT}{path}', data=json.dumps(data).encode() if data else None, headers=headers or {}, method='POST' if data else 'GET')
    try:
        with urllib.request.urlopen(req, timeout=10) as r: return r.status, r.read().decode()
    except urllib.error.HTTPError as e: return e.code, e.read().decode()

async def test_server(browser):
    print('B  Server-Modus')
    st, body = http('/api/config'); cfg = json.loads(body)
    check('/api/config', st == 200 and cfg.get('denkwerkstatt') == 1 and cfg.get('password') is True)
    check('ohne Passwort abgelehnt', http('/api/llm', {'system': 's', 'user': 'x'})[0] == 401)
    st, body = http('/api/llm', {'system': 's', 'user': 'x', 'fast': True}, {'x-app-password': 'geheim'})
    check('mit Passwort beantwortet', st == 200 and json.loads(body).get('text'))
    check('fremder Anbieter abgelehnt', http('/api/llm', {'system': 's', 'user': 'x', 'provider': 'mistral', 'model': 'm'}, {'x-app-password': 'geheim'})[0] == 400)
    ctx = await new_ctx(browser); pg = await ctx.new_page(); errs = watch(pg)
    ids = []; pg.on('request', lambda r: ids.append(r.headers.get('x-dw-client')) if r.url.endswith('/api/llm') else None)
    await pg.goto(f'http://localhost:{SRV_PORT}/'); await pg.wait_for_timeout(1500)
    check('Seite erkennt Server', 'Server' in await pg.text_content('#ai'))
    await pg.click('[data-act=map]'); await pg.wait_for_timeout(800)
    check('fehlendes Passwort öffnet Einstellungen', await pg.is_visible('#kidlg'))
    await pg.fill('#ki-pw', 'geheim'); await pg.click('#ki-test'); await pg.wait_for_timeout(800)
    check('Verbindungstest grün', 'funktioniert' in await pg.text_content('#ki-status'))
    await pg.click('#ki-save'); await pg.click('[data-act=map]'); await pg.wait_for_timeout(800)
    check('Landkarte über Server', await pg.locator('.lens').count() >= 1)
    await pg.click('#ai'); await pg.wait_for_timeout(500)
    check('Modellwahl auf dem Server sichtbar', await pg.is_visible('#ki-sprov'))
    await pg.select_option('#ki-sprov', 'anthropic'); await pg.fill('#ki-smodel', 'claude-sonnet-5-5'); await pg.click('#ki-save'); await pg.wait_for_timeout(300)
    await pg.click('.seg [data-v=schreiben]'); await pg.click('[data-act=review]'); await pg.wait_for_timeout(800)
    check('Prüfen über gewählten Anbieter', await pg.locator('.note.prov').count() >= 1)
    await pg.reload(); await pg.wait_for_timeout(800); await pg.click('[data-act=review]'); await pg.wait_for_timeout(800)
    check('jede Anfrage trägt dieselbe zufällige Browser-Kennung, auch nach dem Neuladen', len(ids) >= 3 and len(set(ids)) == 1 and re.fullmatch(r'[0-9a-f]{24}', ids[0] or ''), str(ids))
    other = await ctx.browser.new_context(); p2 = await other.new_page(); i2 = []
    p2.on('request', lambda r: i2.append(r.headers.get('x-dw-client')) if r.url.endswith('/api/llm') else None)
    await p2.goto(f'http://localhost:{SRV_PORT}/'); await p2.wait_for_timeout(800)
    await p2.click('[data-act=map]'); await p2.wait_for_timeout(500)
    check('ein anderer Browser hat eine andere Kennung', i2 and i2[0] and i2[0] != ids[0], str(i2))
    await other.close()
    check('keine Skriptfehler', not errs, '; '.join(errs))
    await ctx.close()

async def test_direct(browser):
    print('C  Direktmodus')
    ctx = await new_ctx(browser); pg = await ctx.new_page(); errs = watch(pg)
    await pg.goto(PAGE); await pg.wait_for_timeout(1500)
    await pg.click('[data-act=map]'); await pg.wait_for_timeout(500)
    check('ohne Einstellungen öffnet sich der Dialog', await pg.is_visible('#kidlg'))
    await pg.select_option('#ki-prov', 'compat'); await pg.fill('#ki-base', f'http://localhost:{MOCK_PORT}/v1')
    await pg.click('#ki-list'); await pg.wait_for_timeout(600)
    check('Modelle abrufen', '2 Modelle' in await pg.text_content('#ki-status'))
    await pg.fill('#ki-model', 'modell-a'); await pg.click('#ki-test'); await pg.wait_for_timeout(800)
    check('Verbindungstest grün', 'funktioniert' in await pg.text_content('#ki-status'))
    await pg.click('#ki-save'); await pg.click('[data-act=map]'); await pg.wait_for_timeout(800)
    check('Landkarte direkt', await pg.locator('.lens').count() >= 1)
    await pg.click('#ai'); await pg.fill('#ki-base', 'http://localhost:9/v1'); await pg.click('#ki-test'); await pg.wait_for_timeout(800)
    check('verständliche Meldung bei falscher Adresse', 'Keine Verbindung' in await pg.text_content('#ki-status'))
    await pg.click('#ki-cancel')
    async with pg.expect_download() as info:
        await pg.click('[data-act=dlread]')
    d = await info.value
    check('Lese-Export ohne Claude als Datei', d.suggested_filename.startswith('notizen-') and '# Lesenotizen' in Path(await d.path()).read_text(encoding='utf-8'), d.suggested_filename)
    await pg.click('.seg [data-v=schreiben]')
    async with pg.expect_download() as info:
        await pg.click('#dlbtn')
    check('Text-Download ohne Claude', (await info.value).suggested_filename.endswith('.md'))
    check('keine Skriptfehler', not errs, '; '.join(errs))
    await ctx.close()

def wait_port(port, t=10):
    end = time.time() + t
    while time.time() < end:
        with socket.socket() as s:
            if s.connect_ex(('127.0.0.1', port)) == 0: return
        time.sleep(0.2)
    raise RuntimeError(f'Port {port} antwortet nicht')

async def main():
    if not (LIB / 'pdfjs-dist').exists():
        sys.exit('Bitte zuerst im Ordner tests "npm install" ausführen.')
    env = dict(os.environ, MOCK_PORT=str(MOCK_PORT), PORT=str(SRV_PORT), APP_PASSWORD='geheim', LLM_PROVIDER='compat', LLM_MODEL='modell-a', LLM_FAST_MODEL='modell-b',
               COMPAT_BASE_URL=f'http://localhost:{MOCK_PORT}/v1', ANTHROPIC_API_KEY='sk-test', ANTHROPIC_BASE_URL=f'http://localhost:{MOCK_PORT}/v1', ALLOW_MODEL_CHOICE='1', RATE_LIMIT_PER_MIN='200')
    procs = [subprocess.Popen(['node', str(ROOT / 'tests' / 'mock_upstream.js')], env=env, stderr=subprocess.DEVNULL),
             subprocess.Popen(['node', str(ROOT / 'server.js')], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)]
    try:
        wait_port(MOCK_PORT); wait_port(SRV_PORT)
        with tempfile.TemporaryDirectory() as td:
            fx = Path(td); make_fixtures(fx)
            async with async_playwright() as p:
                kw = {'args': ['--no-sandbox']}
                if os.environ.get('CHROME_PATH'): kw['executable_path'] = os.environ['CHROME_PATH']
                browser = await p.chromium.launch(**kw)
                await test_claude(browser, fx); await test_server(browser); await test_direct(browser); await test_touch(browser)
                await test_antworten(browser); await test_speicher(browser); await test_kein_html(browser); await test_artefakt(browser, fx); await test_einbau(browser); await test_projects(browser); await test_long(browser)
                await test_import_logik(browser); await test_didaktik(browser); await test_fehler_schluessel(browser); await test_tastatur(browser); await test_zeitlimit(browser)
                await browser.close()
    finally:
        for pr in procs: pr.terminate()
    print(f'\n{len(FAILS)} Fehler' if FAILS else '\nAlles grün.')
    sys.exit(1 if FAILS else 0)

asyncio.run(main())
