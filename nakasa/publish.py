import os, time, tempfile, datetime as dt
import requests
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload
from google.oauth2.credentials import Credentials
from .common import SB, log, setting, set_setting, set_status, bump_fail, tg_send, drop_render, now_iso
from .media import download

IG_BASE = os.getenv('IG_GRAPH_BASE') or 'https://graph.instagram.com'
G = IG_BASE + (('/' + os.getenv('GRAPH_VERSION')) if os.getenv('GRAPH_VERSION') else '')


def ig_token():
    # token terbaru disimpan di tabel settings (diperbarui otomatis tiap 20 hari); cadangan: secret GitHub
    return setting('ig_token') or os.environ.get('IG_ACCESS_TOKEN', '')


def refresh_ig_token():
    """Token Instagram berlaku 60 hari; perbarui tiap 20 hari lalu simpan di Supabase."""
    tok = ig_token()
    if not tok or 'graph.instagram.com' not in IG_BASE:
        return
    last = float(setting('ig_token_ts', 0) or 0)
    if not last:  # pertama kali: catat saja
        set_setting('ig_token', tok)
        set_setting('ig_token_ts', time.time())
        return
    if time.time() - last < 20 * 86400:
        return
    r = requests.get(IG_BASE + '/refresh_access_token', timeout=30,
                     params={'grant_type': 'ig_refresh_token', 'access_token': tok}).json()
    if r.get('access_token'):
        set_setting('ig_token', r['access_token'])
        set_setting('ig_token_ts', time.time())
        log('info', 'instagram', 'token diperbarui')
    else:
        tg_send('Token Instagram gagal diperbarui: ' + str(r)[:200] + '\nBuat token baru di dashboard Meta dan perbarui secret IG_ACCESS_TOKEN.')


def yt_client():
    creds = Credentials(None, refresh_token=os.environ['YT_REFRESH_TOKEN'],
                        token_uri='https://oauth2.googleapis.com/token',
                        client_id=os.environ['YT_CLIENT_ID'], client_secret=os.environ['YT_CLIENT_SECRET'])
    return build('youtube', 'v3', credentials=creds, cache_discovery=False)


def tags(p):
    return ' '.join('#' + h.lstrip('#') for h in (p.get('hashtags') or []))


def publish_youtube(path, p):
    body = {'snippet': {'title': (p['title'] or '')[:88] + ' #Shorts',
                        'description': (p['caption'] or '') + '\n\n' + tags(p) + '\n\nKonten dibantu AI.',
                        'categoryId': '27', 'defaultLanguage': 'id'},
            'status': {'privacyStatus': os.getenv('YT_PRIVACY') or 'private', 'selfDeclaredMadeForKids': False}}
    req = yt_client().videos().insert(part='snippet,status', body=body,
                                      media_body=MediaFileUpload(path, mimetype='video/mp4', resumable=True))
    resp = None
    while resp is None:
        _, resp = req.next_chunk()
    return resp['id'], 'https://youtube.com/shorts/' + resp['id']


def publish_instagram(video_url, p):
    uid, tok = os.environ['IG_USER_ID'], ig_token()
    data = {'media_type': 'REELS', 'video_url': video_url, 'share_to_feed': 'true',
            'caption': (p['caption'] or '') + '\n\n' + tags(p) + '\n\nKonten dibantu AI.', 'access_token': tok}
    cov = SB.table('assets').select('url').eq('content_id', p['content_id']).eq('kind', 'cover').limit(1).execute().data
    if cov:  # sampul Reels dari gambar sampul buatan sendiri
        data['cover_url'] = cov[0]['url']
    c = requests.post(G + '/' + uid + '/media', timeout=60, data=data).json()
    if 'id' not in c:
        raise RuntimeError('IG gagal membuat kontainer: ' + str(c))
    for _ in range(40):  # tunggu Instagram selesai memproses video
        st = requests.get(G + '/' + c['id'], timeout=30,
                          params={'fields': 'status_code', 'access_token': tok}).json().get('status_code')
        if st == 'FINISHED':
            break
        if st == 'ERROR':
            raise RuntimeError('IG gagal memproses video')
        time.sleep(10)
    m = requests.post(G + '/' + uid + '/media_publish', timeout=60,
                      data={'creation_id': c['id'], 'access_token': tok}).json()
    if 'id' not in m:
        raise RuntimeError('IG gagal publish: ' + str(m))
    return m['id']


def step_publish(limit=2):  # dipicu tombol Upload di Telegram
    today = dt.datetime.now(dt.timezone.utc).date().isoformat()
    done_today = SB.table('content_items').select('id').eq('status', 'PUBLISHED').gte('updated_at', today).execute().data
    if len(done_today) >= int(setting('max_per_day', 6)):
        return 0
    items = SB.table('content_items').select('*').eq('status', 'APPROVED_FINAL').limit(limit).execute().data
    n = 0
    for c in items:
        cid, hasil = c['id'], []
        try:
            asset = (SB.table('assets').select('url').eq('content_id', cid).eq('kind', 'render')
                     .order('created_at', desc=True).limit(1).execute().data[0])
            path = os.path.join(tempfile.mkdtemp(), 'v.mp4')
            download(asset['url'], path)
            for p in SB.table('publications').select('*').eq('content_id', cid).execute().data:
                if p['status'] in ('published', 'manual_sent'):
                    continue
                plat, upd = p['platform'], {}
                if plat == 'youtube' and os.getenv('YT_REFRESH_TOKEN'):
                    pid, url = publish_youtube(path, p)
                    upd = {'platform_post_id': pid, 'post_url': url, 'status': 'published'}
                    hasil.append('YouTube: ' + url + (' (privat)' if (os.getenv('YT_PRIVACY') or 'private') == 'private' else ''))
                elif plat == 'instagram' and ig_token():
                    upd = {'platform_post_id': publish_instagram(asset['url'], p), 'status': 'published'}
                    hasil.append('Instagram: Reels terunggah')
                else:  # TikTok dan platform tanpa kunci: kirim caption untuk diunggah manual
                    tg_send('CAPTION ' + plat.upper() + ' (videonya ada di pesan di atas; unggah manual)\n\n' +
                            (p['caption'] or '') + '\n' + tags(p))
                    upd = {'status': 'manual_sent'}
                    hasil.append(plat.title() + ': caption dikirim, unggah manual')
                upd['published_at'] = now_iso()
                SB.table('publications').update(upd).eq('id', p['id']).execute()
            set_status(cid, 'PUBLISHED')
            drop_render(cid)  # video sudah di tujuan; kosongkan penyimpanan
            tg_send('✅ ' + c['title'] + '\n' + '\n'.join(hasil))
            n += 1
        except Exception as e:
            bump_fail(c, 'publish_fail', e)
    return n
