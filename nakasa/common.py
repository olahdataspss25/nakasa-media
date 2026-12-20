import os, sys, json, re, time, copy, traceback, datetime as dt
import requests
from supabase import create_client

SB = create_client(os.environ['SUPABASE_URL'], os.environ['SUPABASE_SERVICE_KEY'])
TG_TOKEN = os.environ['TELEGRAM_BOT_TOKEN']
TG_CHAT = os.environ['TELEGRAM_CHAT_ID']
GEMINI_KEY = os.environ['GEMINI_API_KEY']
GEMINI_MODEL = os.getenv('GEMINI_MODEL') or 'gemini-2.5-flash'
GEMINI_FALLBACK = os.getenv('GEMINI_FALLBACK_MODEL') or ''
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UA = {'User-Agent': 'NakasaMediaBot/1.0 (kontak: email-anda@example.com)'}


def now_iso():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def log(level, workflow, message, payload=None):
    print('[' + level + '] ' + workflow + ': ' + str(message))
    try:
        SB.table('system_logs').insert({'level': level, 'workflow': workflow,
                                        'message': str(message)[:500], 'payload': payload or {}}).execute()
    except Exception:
        pass


def setting(key, default=None):
    rows = SB.table('settings').select('value').eq('key', key).execute().data
    return rows[0]['value'] if rows else default


def set_setting(key, value):
    SB.table('settings').upsert({'key': key, 'value': value}).execute()


def set_status(cid, status, **extra):
    SB.table('content_items').update({'status': status, **extra}).eq('id', cid).execute()


def bump_fail(c, key, err, limit=3):
    # hitung kegagalan; setelah 3x konten ditandai FAILED dan CEO diberi tahu (lengkap dengan lokasi galat)
    where = ''
    try:
        fr = traceback.extract_tb(sys.exc_info()[2])[-1]
        where = ' @ ' + os.path.basename(fr.filename) + ':' + str(fr.lineno) + ' ' + fr.name
    except Exception:
        pass
    meta = dict(c.get('meta') or {})
    meta[key] = int(meta.get(key, 0)) + 1
    SB.table('content_items').update({'meta': meta}).eq('id', c['id']).execute()
    log('error', key, c['title'] + ' | ' + str(err) + where, {'trace': traceback.format_exc()[-1500:]})
    if meta[key] >= limit:
        set_status(c['id'], 'FAILED')
        tg_send('GAGAL (' + key + '): ' + c['title'] + '\n' + str(err)[:300] + where)


# ---------- LLM (Gemini) ----------
def load_prompt(agent):
    read = lambda n: open(os.path.join(ROOT, 'prompts', n), encoding='utf-8').read()
    return read('global.md') + '\n\n' + read(agent + '.md')


class QuotaExceeded(Exception):
    """Kuota gratis Gemini habis (per menit atau per hari). Bukan kesalahan topik."""


def _gemini_call(model, body, retries, agent):
    url = 'https://generativelanguage.googleapis.com/v1beta/models/' + model + ':generateContent'
    body = copy.deepcopy(body)
    last = ''
    for i in range(retries):
        r = requests.post(url, headers={'x-goog-api-key': GEMINI_KEY}, json=body, timeout=180)
        if r.status_code == 429:
            last = '429 ' + r.text[:300]
            if 'perday' in r.text.lower().replace(' ', '').replace('_', ''):
                raise QuotaExceeded('kuota harian ' + model + ' habis')
            m = re.search(r'"retryDelay":\s*"(\d+)', r.text)
            time.sleep(min(int(m.group(1)) + 3 if m else 65, 90))  # tunggu sesuai saran Google
            continue
        if r.status_code in (500, 503):
            last = str(r.status_code) + ' ' + r.text[:300]
            time.sleep(20 * (i + 1))
            continue
        if r.status_code != 200:
            raise RuntimeError('Gemini ' + agent + ' HTTP ' + str(r.status_code) + ': ' + r.text[:300])
        try:
            txt = r.json()['candidates'][0]['content']['parts'][0]['text']
        except Exception:
            last = 'respons kosong: ' + r.text[:300]
            continue
        txt = re.sub(r'^```(?:json)?|```$', '', txt.strip(), flags=re.M).strip()
        try:
            return json.loads(txt)
        except json.JSONDecodeError:
            last = 'bukan JSON valid: ' + txt[:150]
            body['contents'] += [{'role': 'model', 'parts': [{'text': txt}]},
                                 {'role': 'user', 'parts': [{'text': 'Output bukan JSON valid. Kirim ulang HANYA JSON valid.'}]}]
    if last.startswith('429'):
        raise QuotaExceeded('kuota per menit habis (' + model + ')')
    raise RuntimeError('LLM gagal untuk agent ' + agent + ' | ' + last)


def llm(agent, payload, temperature=0.6, retries=4):
    body = {
        'system_instruction': {'parts': [{'text': load_prompt(agent)}]},
        'contents': [{'role': 'user', 'parts': [{'text': json.dumps(payload, ensure_ascii=False)}]}],
        'generationConfig': {'responseMimeType': 'application/json', 'temperature': temperature,
                             'maxOutputTokens': 8192},
    }
    models = [GEMINI_MODEL]
    if GEMINI_FALLBACK and GEMINI_FALLBACK != GEMINI_MODEL:
        models.append(GEMINI_FALLBACK)  # model cadangan dengan kuota terpisah (opsional)
    for k, model in enumerate(models):
        try:
            return _gemini_call(model, body, retries, agent)
        except QuotaExceeded:
            if k == len(models) - 1:
                raise
            print('kuota ' + model + ' habis, pindah ke ' + models[k + 1])


# ---------- Telegram ----------
def tg(method, **data):
    return requests.post('https://api.telegram.org/bot' + TG_TOKEN + '/' + method, json=data, timeout=60).json()


def tg_send(text, buttons=None):
    data = {'chat_id': TG_CHAT, 'text': text[:4000]}
    if buttons:
        data['reply_markup'] = {'inline_keyboard': buttons}
    return tg('sendMessage', **data)


def tg_video(path, caption, buttons=None):
    data = {'chat_id': TG_CHAT, 'caption': caption[:1000], 'supports_streaming': 'true'}
    if buttons:
        data['reply_markup'] = json.dumps({'inline_keyboard': buttons})
    with open(path, 'rb') as f:
        r = requests.post('https://api.telegram.org/bot' + TG_TOKEN + '/sendVideo',
                          data=data, files={'video': f}, timeout=300)
    return r.json()


def tg_document(path, caption=''):
    """Kirim file sebagai dokumen agar kualitas gambar asli terjaga (tidak dikompres Telegram)."""
    with open(path, 'rb') as f:
        r = requests.post('https://api.telegram.org/bot' + TG_TOKEN + '/sendDocument',
                          data={'chat_id': TG_CHAT, 'caption': caption[:1000]}, files={'document': f}, timeout=120)
    return r.json()


def request_approval(cid, gate, text, video_path=None):
    SB.table('approvals').delete().eq('content_id', cid).eq('gate', gate).eq('status', 'pending').execute()
    ap = SB.table('approvals').insert({'content_id': cid, 'gate': gate}).execute().data[0]
    kb = [[{'text': '✅ Setuju', 'callback_data': ap['id'] + ':a'},
           {'text': '✏️ Revisi', 'callback_data': ap['id'] + ':v'},
           {'text': '❌ Tolak', 'callback_data': ap['id'] + ':r'}]]
    head = 'GERBANG ' + str(gate) + '\n'
    return tg_video(video_path, head + text, kb) if video_path else tg_send(head + text, kb)


def storage_path(url):
    return url.split('/renders/', 1)[1].split('?')[0]


def drop_render(cid):
    """Hapus file video di Supabase Storage (dan catatannya) agar penyimpanan gratis tidak penuh."""
    try:
        rows = SB.table('assets').select('id,url').eq('content_id', cid).in_('kind', ['render', 'cover']).execute().data
        for r in rows:
            try:
                SB.storage.from_('renders').remove([storage_path(r['url'])])
            except Exception:
                pass
            SB.table('assets').delete().eq('id', r['id']).execute()
    except Exception as e:
        log('warn', 'drop_render', str(e))


def poll_telegram():
    # baca tombol yang ditekan CEO sejak tick terakhir; trigger SQL memindahkan status konten
    offset = int(setting('tg_offset', 0))
    res = tg('getUpdates', offset=offset, timeout=0, allowed_updates=['callback_query'])
    for u in res.get('result', []):
        offset = u['update_id'] + 1
        cq = u.get('callback_query')
        if not cq or str(cq['from']['id']) != str(TG_CHAT):
            continue
        data = cq['data']
        if data == 'noop':
            tg('answerCallbackQuery', callback_query_id=cq['id'], text='Sedang diproses')
            continue
        if data.startswith('up:'):  # tombol Upload: masuk antrean unggah ke media sosial
            SB.table('content_items').update({'status': 'APPROVED_FINAL'}).eq('id', data[3:]).eq('status', 'QA_PASSED').execute()
            tg('answerCallbackQuery', callback_query_id=cq['id'], text='Masuk antrean upload')
            tg('editMessageReplyMarkup', chat_id=TG_CHAT, message_id=cq['message']['message_id'],
               reply_markup={'inline_keyboard': [[{'text': '⏳ Menunggu diunggah...', 'callback_data': 'noop'}]]})
            continue
        if data.startswith('del:'):  # tombol Hapus pada video mode otomatis
            SB.table('content_items').update({'status': 'REJECTED'}).eq('id', data[4:]).execute()
            drop_render(data[4:])
            tg('answerCallbackQuery', callback_query_id=cq['id'], text='Dihapus')
            tg('deleteMessage', chat_id=TG_CHAT, message_id=cq['message']['message_id'])
            continue
        ap_id, d = data.split(':')
        decision = {'a': 'approved', 'v': 'revise', 'r': 'rejected'}[d]
        SB.table('approvals').update({'status': decision}).eq('id', ap_id).eq('status', 'pending').execute()
        tg('answerCallbackQuery', callback_query_id=cq['id'], text='Tercatat: ' + decision)
        tg('editMessageReplyMarkup', chat_id=TG_CHAT,
           message_id=cq['message']['message_id'], reply_markup={'inline_keyboard': []})
    set_setting('tg_offset', offset)
