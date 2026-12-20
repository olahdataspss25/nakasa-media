import os, datetime as dt
import requests
from .common import SB, llm, log, setting, tg_send, storage_path
from .publish import yt_client, G, ig_token, refresh_ig_token


def collect_metrics():
    since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=14)).isoformat()
    pubs = SB.table('publications').select('*').eq('status', 'published').gte('published_at', since).execute().data
    yt = {p['platform_post_id']: p for p in pubs if p['platform'] == 'youtube'}
    if yt and os.getenv('YT_REFRESH_TOKEN'):
        res = yt_client().videos().list(part='statistics', id=','.join(list(yt)[:50])).execute()
        for v in res.get('items', []):
            s = v['statistics']
            SB.table('metrics').insert({'publication_id': yt[v['id']]['id'], 'views': int(s.get('viewCount', 0)),
                                        'likes': int(s.get('likeCount', 0)),
                                        'comments': int(s.get('commentCount', 0))}).execute()
    tok = ig_token()
    for p in pubs:
        if p['platform'] == 'instagram' and tok:
            r = requests.get(G + '/' + p['platform_post_id'], timeout=30,
                             params={'fields': 'like_count,comments_count', 'access_token': tok}).json()
            SB.table('metrics').insert({'publication_id': p['id'], 'likes': r.get('like_count'),
                                        'comments': r.get('comments_count')}).execute()


def weekly_insight():
    rows = (SB.table('metrics').select('views,likes,comments,publications(platform,title,content_items(pillar))')
            .order('captured_at', desc=True).limit(200).execute().data)
    if len(rows) < 5:
        return
    out = llm('analytics', {'metrics': rows}, 0.3)
    for i in out.get('insights', []):
        SB.table('insights').insert({'period': 'mingguan', 'finding': i.get('finding'),
                                     'confidence': i.get('confidence'),
                                     'recommendation': '; '.join(out.get('recommendations', []))[:900]}).execute()
    tg_send('INSIGHT MINGGUAN\n' + '\n'.join('- ' + str(r) for r in out.get('recommendations', [])))


def daily_report():
    counts = {}
    for r in SB.table('content_items').select('status').execute().data:
        counts[r['status']] = counts.get(r['status'], 0) + 1
    pending = SB.table('approvals').select('id').eq('status', 'pending').execute().data
    tg_send('LAPORAN NAKASA MEDIA\n' + '\n'.join(k + ': ' + str(v) for k, v in sorted(counts.items())) +
            '\nMenunggu persetujuan: ' + str(len(pending)))


def cleanup_storage(days=5):
    """Hapus video lama yang tidak jadi diunggah, supaya penyimpanan gratis (1 GB) tidak penuh."""
    since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)).isoformat()
    for r in SB.table('assets').select('id,url').in_('kind', ['render', 'cover']).lt('created_at', since).execute().data:
        try:
            SB.storage.from_('renders').remove([storage_path(r['url'])])
        except Exception:
            pass
        SB.table('assets').delete().eq('id', r['id']).execute()


def _batches(items, n=50):
    for i in range(0, len(items), n):
        yield items[i:i + n]


def _simpan_riwayat(rows):
    """Salin judul ke tabel topic_history sebelum dihapus, supaya tidak pernah diusulkan lagi."""
    try:
        known = {r['title'] for r in SB.table('topic_history').select('title').limit(1000).execute().data}
    except Exception:
        return False  # tabel riwayat belum dibuat: jangan hapus apa pun
    new = [{'title': r['title'], 'wiki': ((r.get('meta') or {}).get('wiki') or None)}
           for r in rows if r['title'] not in known]
    if new:
        SB.table('topic_history').insert(new).execute()
    return True


def cleanup_topics():
    """Hapus topik yang tidak disetujui atau sudah lama supaya database tidak menumpuk (judulnya tetap diingat)."""
    now = dt.datetime.now(dt.timezone.utc)
    old = lambda d: (now - dt.timedelta(days=d)).isoformat()
    ttl = int(setting('topic_ttl_days', 2))
    removed = 0
    for status, days in (('IDEA', ttl), ('REJECTED', 1), ('ARCHIVED', 1), ('FAILED', 3), ('QA_PASSED', 30), ('PUBLISHED', 30)):
        rows = (SB.table('content_items').select('id,title,meta').eq('status', status)
                .lt('updated_at', old(days)).limit(500).execute().data)
        if rows and _simpan_riwayat(rows):
            for b in _batches([r['id'] for r in rows]):
                SB.table('content_items').delete().in_('id', b).execute()
            removed += len(rows)
    ideas = SB.table('ideas').select('id,title').lt('created_at', old(7)).limit(500).execute().data
    if ideas and _simpan_riwayat(ideas):
        for b in _batches([i['id'] for i in ideas]):
            used = {r['idea_id'] for r in SB.table('content_items').select('idea_id').in_('idea_id', b).execute().data}
            free = [i for i in b if i not in used]
            if free:
                SB.table('ideas').delete().in_('id', free).execute()
    SB.table('system_logs').delete().lt('created_at', old(30)).execute()
    if removed:
        log('info', 'cleanup', 'topik dihapus: ' + str(removed))


def run_daily():
    collect_metrics()
    refresh_ig_token()
    cleanup_storage()
    cleanup_topics()
    daily_report()
    if dt.date.today().weekday() == 0:  # Senin
        weekly_insight()
