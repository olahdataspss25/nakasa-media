import os, re, time, shutil, tempfile, datetime as dt
from .common import (SB, llm, log, setting, set_setting, set_status, bump_fail, request_approval,
                     poll_telegram, tg_send, tg_video, tg_document, QuotaExceeded)
from .sources import gather_sources, fetch_news, fetch_wiki_feed, page_exists
from . import media
from .publish import step_publish

MIN_WORDS = 175  # naskah lebih pendek dari ini diminta diperpanjang (target video 60 detik)
PILLARS = ('tech', 'history', 'crossover', 'mystery', 'money', 'world')
MODE = {'tech': 'teknologi', 'history': 'sejarah', 'crossover': 'teknologi dalam sejarah',
        'mystery': 'misteri dan fakta mengejutkan', 'money': 'uang dan kehidupan',
        'world': 'fenomena dunia'}


def auto_mode():
    # mode otomatis: tanpa Gerbang 1 dan 2; video langsung dikirim ke Telegram dengan tombol Hapus
    return str(setting('auto_mode', True)).lower() != 'false'


def topic_gate():
    # True = judul topik tetap diajukan ke CEO (Gerbang 1) walau mode otomatis aktif
    return str(setting('topic_gate', True)).lower() != 'false'


def researchable(ideas, minimum=12):
    """Utamakan ide yang halaman Wikipedia-nya ada, supaya riset dan pemeriksaan fakta punya bahan."""
    ok = [i for i in ideas if (i.get('wiki_title') or '').strip() and page_exists(i['wiki_title'].strip())]
    rest = [i for i in ideas if i not in ok]
    return ok + rest[:max(0, minimum - len(ok))]


def kata(t):
    return set(w for w in re.findall(r'[a-z0-9]+', (t or '').lower()) if len(w) > 3)


def riwayat_topik(days=180):
    """Semua judul yang pernah diajukan (termasuk yang ditolak atau tidak dipilih) dan judul Wikipedia yang pernah dipakai."""
    since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)).isoformat()
    items = SB.table('content_items').select('title,meta').gte('created_at', since).order('created_at', desc=True).execute().data
    ideas = SB.table('ideas').select('title').gte('created_at', since).order('created_at', desc=True).execute().data
    try:  # riwayat jangka panjang (judul yang sudah dihapus dari tabel utama); abaikan bila tabelnya belum dibuat
        hist = SB.table('topic_history').select('title,wiki').order('created_at', desc=True).limit(1000).execute().data
    except Exception:
        hist = []
    titles = list(dict.fromkeys([x['title'] for x in items] + [x['title'] for x in ideas] + [x['title'] for x in hist]))
    wikis = {((x.get('meta') or {}).get('wiki') or '').strip().lower() for x in items}
    wikis |= {(x.get('wiki') or '').strip().lower() for x in hist}
    wikis.discard('')
    return titles, wikis


def kembar(idea, words_list, wikis):
    """Ide dianggap kembar bila halaman Wikipedia-nya sama atau katanya sangat mirip dengan judul lama."""
    w = (idea.get('wiki_title') or '').strip().lower()
    if w and w in wikis:
        return True
    a = kata(idea.get('title'))
    return any(a and b and len(a & b) / len(a | b) >= 0.5 for b in words_list)


def ideation():  # WF-01, dijalankan tiap hari
    jumlah = int(setting('topics_per_day', 5))
    titles, wikis = riwayat_topik()
    old_words = [kata(t) for t in titles]
    fresh = []
    for _ in range(2):  # bila banyak ide kembar, minta sekali lagi
        avoid = (titles + [f['title'] for f in fresh])[:200]
        raw = llm('trend_scout', {'today': dt.date.today().isoformat(), 'news': fetch_news(),
                                  'wiki_feed': fetch_wiki_feed(), 'avoid_titles': avoid}, 0.9)['ideas']
        words = old_words + [kata(f['title']) for f in fresh]
        cand = []
        for i in raw:
            if i.get('title') and not kembar(i, words + [kata(c['title']) for c in cand], wikis):
                cand.append(i)
        fresh += researchable(cand, minimum=max(jumlah, 6))  # utamakan yang punya halaman Wikipedia
        if len(fresh) >= max(jumlah * 2, 10):
            break
    raw = fresh
    wiki_by_title = {i.get('title'): (i.get('wiki_title') or '').strip() for i in raw}
    recent = titles[:200]
    if len(raw) < jumlah:
        tg_send('Hanya ' + str(len(raw)) + ' topik baru yang ditemukan karena sebagian besar mirip dengan topik lama.')
    rows = []
    for i in raw:
        if i.get('pillar') in PILLARS:
            sc = i.get('scores', {})
            rows.append({'title': i['title'], 'pillar': i['pillar'], 'angle': i.get('angle'),
                         'why_now': i.get('why_now'), 'sources': i.get('sources', []),
                         'score_viral': sc.get('viral'), 'score_edu': sc.get('edu'),
                         'score_visual': sc.get('visual'), 'score_safety': sc.get('safety')})
    saved = {s['id']: s for s in SB.table('ideas').insert(rows).execute().data}
    brief = [{'idea_id': k, 'title': v['title'], 'pillar': v['pillar'], 'angle': v['angle'],
              'skor': {'viral': v['score_viral'], 'edukasi': v['score_edu'], 'visual': v['score_visual'],
                       'aman': v['score_safety']}} for k, v in saved.items()]
    plan = llm('head_of_content', {'ideas': brief, 'avoid_titles': recent, 'ratio': setting('pillar_ratio'), 'jumlah': jumlah})
    auto, queued, asked = auto_mode(), 0, 0
    for it in plan['items']:
        idea = saved.get(it.get('idea_id'))
        if not idea:
            continue
        risk = it.get('risk') if it.get('risk') in ('low', 'med', 'high') else 'med'
        skip_gate = auto and risk != 'high' and not topic_gate()  # topik berisiko tinggi selalu minta persetujuan
        c = SB.table('content_items').insert({
            'idea_id': idea['id'], 'title': idea['title'], 'pillar': idea['pillar'],
            'status': 'SELECTED' if skip_gate else 'IDEA', 'risk': risk,
            'meta': {'series': it.get('series'), 'angle': it.get('angle'), 'slot': it.get('publish_slot'),
                     'wiki': wiki_by_title.get(idea['title'])}}).execute().data[0]
        if skip_gate:
            queued += 1
        else:
            request_approval(c['id'], 1, 'Judul: ' + idea['title'] + '\nPilar: ' + idea['pillar'] +
                             '\nSudut: ' + str(it.get('angle')) + '\nKenapa menarik: ' + str(idea.get('why_now')) +
                             '\nRisiko: ' + risk)  # Gerbang 1 (topik)
            asked += 1
    if auto and queued:
        tg_send('Minggu ini ' + str(queued) + ' topik masuk antrean produksi otomatis. '
                'Videonya akan dikirim satu per satu ke sini.')
    if asked:
        tg_send(str(asked) + ' topik menunggu persetujuan Anda. Tekan Setuju pada yang menarik' +
                ('; naskah dan videonya lalu dibuat otomatis dan dikirim ke sini.' if auto else '.'))


def step_research_script(limit=1):  # WF-02
    items = SB.table('content_items').select('*').in_('status', ['SELECTED', 'RESEARCHED', 'REVISE']).limit(limit).execute().data
    done = 0
    for c in items:
        cid, meta = c['id'], (c.get('meta') or {})
        try:
            if c['status'] == 'SELECTED':
                try:  # kata kunci pendek supaya Wikipedia menemukan halaman yang tepat
                    queries = llm('search_query', {'title': c['title'], 'angle': meta.get('angle'),
                                                   'pillar': c['pillar']}, 0.2)
                except Exception:
                    queries = None
                hint = (meta.get('wiki') or '').strip()
                if hint:  # judul halaman Wikipedia dari tahap ideasi dicoba lebih dulu
                    queries = queries or {'id': [], 'en': []}
                    queries['id'] = [hint] + list(queries.get('id') or [])
                    queries['en'] = [hint] + list(queries.get('en') or [])
                fs = llm('research', {'topic': c['title'], 'angle': meta.get('angle'),
                                      'mode': MODE.get(c['pillar'], 'umum'),
                                      'source_texts': gather_sources(c['title'], c['pillar'], queries)}, 0.2)
                SB.table('fact_sheets').insert({'content_id': cid, 'claims': fs['claims'],
                                                'sensitivity': fs.get('sensitivity')}).execute()
                set_status(cid, 'RESEARCHED')
            sheet = (SB.table('fact_sheets').select('claims').eq('content_id', cid)
                     .order('created_at', desc=True).limit(1).execute().data[0]['claims'])
            note = ''
            if c['status'] == 'REVISE':
                last = (SB.table('approvals').select('ceo_note').eq('content_id', cid).eq('gate', 2)
                        .order('requested_at', desc=True).limit(1).execute().data)
                note = (last[0]['ceo_note'] if last else None) or 'CEO meminta revisi: perbaiki hook, alur, dan akurasi.'
            version = len(SB.table('scripts').select('id').eq('content_id', cid).execute().data)
            best = None
            for _ in range(3):  # maksimal 3 percobaan naskah
                version += 1
                sc = llm('scriptwriter', {'topic': c['title'], 'fact_sheet': sheet,
                                          'humor_allowed': c['humor_allowed'], 'revision_note': note})
                fc = llm('fact_checker', {'fact_sheet': sheet, 'script': sc['script'], 'scenes': sc['scenes']}, 0.1)
                SB.table('scripts').insert({
                    'content_id': cid, 'version': version, 'script': sc['script'], 'scenes': sc['scenes'],
                    'word_count': sc.get('word_count'), 'est_duration_sec': sc.get('est_duration_sec'),
                    'accuracy_score': fc.get('accuracy_score'), 'verdict': fc['verdict'],
                    'issues': fc.get('issues')}).execute()
                if fc['verdict'] == 'PASS':
                    best = (sc, fc)
                    words = len(sc['script'].split())
                    if words >= MIN_WORDS:
                        break
                    note = ('Naskah baru %d kata, terlalu pendek untuk video 60 detik. Panjangkan menjadi 190 sampai 215 kata '
                            'dengan penjelasan yang lebih detail dan kompleks: sebab-akibat selangkah demi selangkah, '
                            'perumpamaan sehari-hari yang ditandai sebagai perumpamaan, penjelasan istilah, dan pengecualian. '
                            'Jangan menambah angka, nama, atau klaim baru di luar fact_sheet.' % words)
                else:
                    note = 'Perbaiki isu fact-check berikut: ' + str(fc.get('issues'))
            if best is None:
                reason = str(fc.get('issues'))[:600]
                set_status(cid, 'FAILED', meta={**meta, 'fail_reason': reason, 'fc_score': fc.get('accuracy_score')})
                tg_send('Naskah gagal fact-check 3x: ' + c['title'] + '\nSkor terakhir: ' +
                        str(fc.get('accuracy_score')) + '\nAlasan: ' + reason[:500])
                done += 1
                continue
            sc, fc = best
            risk = 'high' if fc.get('sensitivity') == 'high' else c['risk']
            set_status(cid, 'FACT_PASSED', humor_allowed=bool(fc.get('humor_allowed', True)), risk=risk)
            if auto_mode() and risk != 'high':
                set_status(cid, 'APPROVED_SCRIPT')  # lewati Gerbang 2
            else:
                request_approval(cid, 2, c['title'] + '\nSkor akurasi: ' + str(fc.get('accuracy_score')) +
                                 ' | Sensitivitas: ' + str(fc.get('sensitivity')) + '\n\n' + sc['script'][:3000])  # Gerbang 2
            done += 1
        except QuotaExceeded:
            raise  # kuota habis: hentikan tick, jangan hitung sebagai kegagalan topik
        except Exception as e:
            bump_fail(c, 'research_fail', e)
    return done


def kirim_sampul(covers, hc):
    """Kirim gambar sampul terpisah (postingan 4:5 dan cerita 9:16) beserta caption-nya."""
    try:
        if covers.get('post'):
            tg_document(covers['post'], 'SAMPUL POSTINGAN (1080x1350)\n\nCaption postingan:\n' + str(hc.get('post_caption') or (hc.get('captions') or {}).get('instagram') or ''))
        if covers.get('story'):
            tg_document(covers['story'], 'SAMPUL CERITA / SAMPUL REELS (1080x1920)\n\nCaption cerita:\n' + str(hc.get('story_caption') or ''))
    except Exception as e:
        log('warn', 'sampul', 'gagal kirim sampul: ' + str(e))


def step_produce(limit=1):  # WF-04 + WF-05 (QA)
    items = SB.table('content_items').select('*').eq('status', 'APPROVED_SCRIPT').limit(limit).execute().data
    done = 0
    for c in items:
        cid, title = c['id'], c['title']
        work = tempfile.mkdtemp(prefix='nakasa_')
        try:
            rows = (SB.table('scripts').select('*').eq('content_id', cid).eq('verdict', 'PASS')
                    .order('version', desc=True).limit(1).execute().data)
            if not rows:  # tidak ada naskah yang lolos: kembalikan ke tahap penulisan naskah
                log('warn', 'produce', 'tidak ada naskah PASS untuk: ' + title)
                set_status(cid, 'RESEARCHED')
                continue
            s = rows[0]
            vd = llm('visual_director', {'topic': title, 'pillar': c['pillar'], 'scenes': s['scenes']})
            vis = vd['scenes']
            hc = llm('hook_caption', {'topic': title, 'script': s['script']})
            judul = (hc.get('titles') or [title])[0]
            capt, tagz = hc.get('captions') or {}, hc.get('hashtags') or {}
            seed = int(cid.replace('-', '')[:6], 16)  # seed sama per video agar gaya kartun konsisten
            out, used, covers = media.render(s['scenes'], vis, work, seed, vd.get('cover_prompt') or '',
                                             hc.get('cover_title') or judul)
            dur, mb = media.duration(out), os.path.getsize(out) / 1e6
            if not 25 <= dur <= 90 or mb > 45:  # QA otomatis
                set_status(cid, 'FAILED')
                tg_send('QA gagal: ' + title + ' | durasi ' + str(round(dur)) + ' dtk, ' + str(round(mb)) + ' MB')
                done += 1
                continue
            path = cid + '/' + str(int(time.time())) + '.mp4'
            with open(out, 'rb') as f:
                SB.storage.from_('renders').upload(path, f.read(), {'content-type': 'video/mp4', 'upsert': 'true'})
            url = SB.storage.from_('renders').get_public_url(path)
            SB.table('assets').insert({'content_id': cid, 'kind': 'render', 'url': url,
                                       'source': 'ffmpeg', 'license': 'milik sendiri'}).execute()
            if covers.get('story'):
                cpath = cid + '/sampul_' + str(int(time.time())) + '.jpg'
                with open(covers['story'], 'rb') as f:
                    SB.storage.from_('renders').upload(cpath, f.read(), {'content-type': 'image/jpeg', 'upsert': 'true'})
                SB.table('assets').insert({'content_id': cid, 'kind': 'cover',
                                           'url': SB.storage.from_('renders').get_public_url(cpath),
                                           'source': 'pillow', 'license': 'milik sendiri'}).execute()
            for u in used:  # catat lisensi setiap aset (SOP-04)
                SB.table('assets').insert({'content_id': cid, 'kind': u['kind'], 'url': u['source'],
                                           'source': u['source'], 'license': u['license']}).execute()
            for plat in ('youtube', 'tiktok', 'instagram'):
                SB.table('publications').upsert({
                    'content_id': cid, 'platform': plat, 'title': judul,
                    'caption': capt.get(plat) or judul, 'hashtags': tagz.get(plat) or [],
                    'idempotency_key': cid + ':' + plat, 'status': 'pending'}, on_conflict='idempotency_key').execute()
            if auto_mode() and c['risk'] != 'high':
                # MODE OTOMATIS: video ke Telegram dengan tombol Upload (ke media sosial) dan Hapus
                tags = ' '.join('#' + h.lstrip('#') for h in (tagz.get('tiktok') or []))
                cap = (judul + '\n[' + c['pillar'] + '] ' + str(round(dur)) + ' dtk\n\n' +
                       (capt.get('tiktok') or '') + '\n' + tags)
                res = tg_video(out, cap, [[{'text': '🚀 Upload', 'callback_data': 'up:' + cid},
                                           {'text': '🗑 Hapus', 'callback_data': 'del:' + cid}]])
                if not res.get('ok'):
                    raise RuntimeError('Telegram menolak video: ' + str(res)[:200])
                kirim_sampul(covers, hc)
                set_status(cid, 'QA_PASSED')
                done += 1
                continue
            set_status(cid, 'QA_PASSED')
            request_approval(cid, 3, title + '\nDurasi ' + str(round(dur)) + ' dtk\n\n' + hc['captions']['youtube'], out)  # Gerbang 3
            kirim_sampul(covers, hc)
            done += 1
        except QuotaExceeded:
            raise
        except Exception as e:
            # kesalahan konfigurasi (secret belum terbaca) langsung dilaporkan, tanpa mengulang 3x
            bump_fail(c, 'produce_fail', e, limit=1 if 'belum terbaca' in str(e) else 3)
        finally:
            shutil.rmtree(work, ignore_errors=True)
    return done


def notify_quota(e):
    # beri tahu CEO paling banyak sekali per 12 jam
    last = float(setting('quota_notice_ts', 0) or 0)
    log('warn', 'quota', str(e))
    if time.time() - last > 12 * 3600:
        tg_send('Kuota gratis Gemini sedang habis (' + str(e)[:120] + '). Robot berhenti sementara '
                'dan melanjutkan otomatis di tick berikutnya. Tidak ada topik yang dibuang.')
        set_setting('quota_notice_ts', time.time())


TICK_BUDGET_SEC = int(os.getenv('TICK_BUDGET_MIN') or 20) * 60  # mulai putaran baru hanya jika belum lewat batas ini


def tick():  # dipicu penjadwal; satu jalan bisa memproses beberapa topik berturut-turut
    if setting('production_paused', False):
        log('info', 'tick', 'produksi dijeda')
        return
    poll_telegram()
    start = time.time()
    try:
        while True:
            did = step_research_script() + step_produce() + (step_publish() or 0)
            if not did or time.time() - start > TICK_BUDGET_SEC:
                break
    except QuotaExceeded as e:
        notify_quota(e)
