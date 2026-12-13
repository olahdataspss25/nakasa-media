import os, time, tempfile, datetime as dt
import requests
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload
from google.oauth2.credentials import Credentials
from .common import SB, log, setting, set_status, bump_fail, tg_video, now_iso
from .media import download

G = 'https://graph.facebook.com/' + (os.getenv('GRAPH_VERSION') or 'v21.0')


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
    uid, tok = os.environ['IG_USER_ID'], os.environ['IG_ACCESS_TOKEN']
    c = requests.post(G + '/' + uid + '/media', timeout=60, data={
        'media_type': 'REELS', 'video_url': video_url, 'share_to_feed': 'true',
        'caption': (p['caption'] or '') + '\n\n' + tags(p) + '\n\nKonten dibantu AI.', 'access_token': tok}).json()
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


def step_publish(limit=1):  # WF-05 bagian akhir
    today = dt.datetime.now(dt.timezone.utc).date().isoformat()
    done = SB.table('content_items').select('id').eq('status', 'PUBLISHED').gte('updated_at', today).execute().data
    if len(done) >= int(setting('max_per_day', 2)):
        return
    items = SB.table('content_items').select('*').eq('status', 'APPROVED_FINAL').limit(limit).execute().data
    for c in items:
        cid = c['id']
        try:
            asset = (SB.table('assets').select('url').eq('content_id', cid).eq('kind', 'render')
                     .order('created_at', desc=True).limit(1).execute().data[0])
            path = os.path.join(tempfile.mkdtemp(), 'v.mp4')
            download(asset['url'], path)
            for p in SB.table('publications').select('*').eq('content_id', cid).execute().data:
                if p['status'] in ('published', 'manual_sent'):
                    continue
                upd = {}
                if p['platform'] == 'youtube' and os.getenv('YT_REFRESH_TOKEN'):
                    pid, url = publish_youtube(path, p)
                    upd = {'platform_post_id': pid, 'post_url': url, 'status': 'published'}
                elif p['platform'] == 'instagram' and os.getenv('IG_ACCESS_TOKEN'):
                    upd = {'platform_post_id': publish_instagram(asset['url'], p), 'status': 'published'}
                else:  # TikTok dan platform tanpa kunci: kirim ke Telegram untuk diunggah manual
                    tg_video(path, 'UNGGAH MANUAL KE ' + p['platform'].upper() + '\n\n' +
                             (p['caption'] or '') + '\n' + tags(p))
                    upd = {'status': 'manual_sent'}
                upd['published_at'] = now_iso()
                SB.table('publications').update(upd).eq('id', p['id']).execute()
            set_status(cid, 'PUBLISHED')
        except Exception as e:
            bump_fail(c, 'publish_fail', e)
