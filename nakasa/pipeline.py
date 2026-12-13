import os, time, shutil, tempfile, datetime as dt
from .common import (SB, llm, log, setting, set_status, bump_fail, request_approval,
                     poll_telegram, tg_send)
from .sources import gather_sources, fetch_news
from . import media
from .publish import step_publish

PILLARS = ('tech', 'history', 'crossover')


def ideation():  # WF-01, dijalankan mingguan
    since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=60)).isoformat()
    recent = [r['title'] for r in SB.table('content_items').select('title').gte('created_at', since).execute().data]
    raw = llm('trend_scout', {'today': dt.date.today().isoformat(), 'news': fetch_news(),
                              'avoid_titles': recent}, 0.8)['ideas']
    rows = []
    for i in raw:
        if i.get('pillar') in PILLARS:
            sc = i.get('scores', {})
            rows.append({'title': i['title'], 'pillar': i['pillar'], 'angle': i.get('angle'),
                         'why_now': i.get('why_now'), 'sources': i.get('sources', []),
                         'score_viral': sc.get('viral'), 'score_edu': sc.get('edu'),
                         'score_visual': sc.get('visual'), 'score_safety': sc.get('safety')})
    saved = {s['id']: s for s in SB.table('ideas').insert(rows).execute().data}
    brief = [{'idea_id': k, 'title': v['title'], 'pillar': v['pillar'], 'angle': v['angle']} for k, v in saved.items()]
    plan = llm('head_of_content', {'ideas': brief, 'avoid_titles': recent, 'ratio': setting('pillar_ratio')})
    for it in plan['items']:
        idea = saved.get(it.get('idea_id'))
        if not idea:
            continue
        risk = it.get('risk') if it.get('risk') in ('low', 'med', 'high') else 'med'
        c = SB.table('content_items').insert({
            'idea_id': idea['id'], 'title': idea['title'], 'pillar': idea['pillar'], 'status': 'IDEA', 'risk': risk,
            'meta': {'series': it.get('series'), 'angle': it.get('angle'), 'slot': it.get('publish_slot')}}).execute().data[0]
        request_approval(c['id'], 1, '[' + idea['pillar'] + '] ' + idea['title'] +
                         '\nSudut: ' + str(it.get('angle')) + '\nRisiko: ' + risk)  # Gerbang 1


def step_research_script(limit=3):  # WF-02
    items = SB.table('content_items').select('*').in_('status', ['SELECTED', 'RESEARCHED', 'REVISE']).limit(limit).execute().data
    for c in items:
        cid, meta = c['id'], (c.get('meta') or {})
        try:
            if c['status'] == 'SELECTED':
                fs = llm('research', {'topic': c['title'], 'angle': meta.get('angle'),
                                      'mode': 'sejarah' if c['pillar'] == 'history' else 'tech',
                                      'source_texts': gather_sources(c['title'], c['pillar'])}, 0.2)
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
                    break
                note = 'Perbaiki isu fact-check berikut: ' + str(fc.get('issues'))
            if fc['verdict'] != 'PASS':
                set_status(cid, 'FAILED')
                tg_send('Naskah gagal fact-check 3x: ' + c['title'] + '\nPerlu keputusan CEO.')
                continue
            risk = 'high' if fc.get('sensitivity') == 'high' else c['risk']
            set_status(cid, 'FACT_PASSED', humor_allowed=bool(fc.get('humor_allowed', True)), risk=risk)
            request_approval(cid, 2, c['title'] + '\nSkor akurasi: ' + str(fc.get('accuracy_score')) +
                             ' | Sensitivitas: ' + str(fc.get('sensitivity')) + '\n\n' + sc['script'][:3000])  # Gerbang 2
        except Exception as e:
            bump_fail(c, 'research_fail', e)


def step_produce(limit=1):  # WF-04 + WF-05 (QA)
    items = SB.table('content_items').select('*').eq('status', 'APPROVED_SCRIPT').limit(limit).execute().data
    for c in items:
        cid, title = c['id'], c['title']
        work = tempfile.mkdtemp(prefix='nakasa_')
        try:
            s = (SB.table('scripts').select('*').eq('content_id', cid).eq('verdict', 'PASS')
                 .order('version', desc=True).limit(1).execute().data[0])
            vis = llm('visual_director', {'topic': title, 'pillar': c['pillar'], 'scenes': s['scenes']})['scenes']
            hc = llm('hook_caption', {'topic': title, 'script': s['script']})
            out, used = media.render(s['scenes'], vis, work)
            dur, mb = media.duration(out), os.path.getsize(out) / 1e6
            if not 20 <= dur <= 60 or mb > 45:  # QA otomatis
                set_status(cid, 'FAILED')
                tg_send('QA gagal: ' + title + ' | durasi ' + str(round(dur)) + ' dtk, ' + str(round(mb)) + ' MB')
                continue
            path = cid + '/' + str(int(time.time())) + '.mp4'
            with open(out, 'rb') as f:
                SB.storage.from_('renders').upload(path, f.read(), {'content-type': 'video/mp4', 'upsert': 'true'})
            url = SB.storage.from_('renders').get_public_url(path)
            SB.table('assets').insert({'content_id': cid, 'kind': 'render', 'url': url,
                                       'source': 'ffmpeg', 'license': 'milik sendiri'}).execute()
            for u in used:  # catat lisensi setiap aset (SOP-04)
                SB.table('assets').insert({'content_id': cid, 'kind': u['kind'], 'url': u['source'],
                                           'source': u['source'], 'license': u['license']}).execute()
            for plat in ('youtube', 'tiktok', 'instagram'):
                SB.table('publications').upsert({
                    'content_id': cid, 'platform': plat, 'title': hc['titles'][0],
                    'caption': hc['captions'][plat], 'hashtags': hc['hashtags'][plat],
                    'idempotency_key': cid + ':' + plat, 'status': 'pending'}, on_conflict='idempotency_key').execute()
            set_status(cid, 'QA_PASSED')
            request_approval(cid, 3, title + '\nDurasi ' + str(round(dur)) + ' dtk\n\n' + hc['captions']['youtube'], out)  # Gerbang 3
        except Exception as e:
            bump_fail(c, 'produce_fail', e)
        finally:
            shutil.rmtree(work, ignore_errors=True)


def tick():  # dijalankan GitHub Actions tiap 30 menit
    if setting('production_paused', False):
        log('info', 'tick', 'produksi dijeda')
        return
    poll_telegram()
    step_research_script()
    step_produce()
    step_publish()
