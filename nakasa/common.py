import os, json, re, time, datetime as dt
import requests
from supabase import create_client

SB = create_client(os.environ['SUPABASE_URL'], os.environ['SUPABASE_SERVICE_KEY'])
TG_TOKEN = os.environ['TELEGRAM_BOT_TOKEN']
TG_CHAT = os.environ['TELEGRAM_CHAT_ID']
GEMINI_KEY = os.environ['GEMINI_API_KEY']
GEMINI_MODEL = os.getenv('GEMINI_MODEL') or 'gemini-2.5-flash'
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
    # hitung kegagalan; setelah 3x konten ditandai FAILED dan CEO diberi tahu
    meta = dict(c.get('meta') or {})
    meta[key] = int(meta.get(key, 0)) + 1
    SB.table('content_items').update({'meta': meta}).eq('id', c['id']).execute()
    log('error', key, c['title'] + ' | ' + str(err))
    if meta[key] >= limit:
        set_status(c['id'], 'FAILED')
        tg_send('GAGAL (' + key + '): ' + c['title'] + '\n' + str(err)[:300])


# ---------- LLM (Gemini) ----------
def load_prompt(agent):
    read = lambda n: open(os.path.join(ROOT, 'prompts', n), encoding='utf-8').read()
    return read('global.md') + '\n\n' + read(agent + '.md')


def llm(agent, payload, temperature=0.6, retries=4):
    url = 'https://generativelanguage.googleapis.com/v1beta/models/' + GEMINI_MODEL + ':generateContent'
    body = {
        'system_instruction': {'parts': [{'text': load_prompt(agent)}]},
        'contents': [{'role': 'user', 'parts': [{'text': json.dumps(payload, ensure_ascii=False)}]}],
        'generationConfig': {'responseMimeType': 'application/json', 'temperature': temperature},
    }
    for i in range(retries):
        r = requests.post(url, headers={'x-goog-api-key': GEMINI_KEY}, json=body, timeout=180)
        if r.status_code in (429, 500, 503):
            time.sleep(30 * (i + 1))  # tunggu kuota gratis pulih
            continue
        r.raise_for_status()
        txt = r.json()['candidates'][0]['content']['parts'][0]['text']
        txt = re.sub(r'^```(?:json)?|```$', '', txt.strip(), flags=re.M).strip()
        try:
            return json.loads(txt)
        except json.JSONDecodeError:
            body['contents'] += [{'role': 'model', 'parts': [{'text': txt}]},
                                 {'role': 'user', 'parts': [{'text': 'Output bukan JSON valid. Kirim ulang HANYA JSON valid.'}]}]
    raise RuntimeError('LLM gagal untuk agent ' + agent)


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


def request_approval(cid, gate, text, video_path=None):
    SB.table('approvals').delete().eq('content_id', cid).eq('gate', gate).eq('status', 'pending').execute()
    ap = SB.table('approvals').insert({'content_id': cid, 'gate': gate}).execute().data[0]
    kb = [[{'text': '✅ Setuju', 'callback_data': ap['id'] + ':a'},
           {'text': '✏️ Revisi', 'callback_data': ap['id'] + ':v'},
           {'text': '❌ Tolak', 'callback_data': ap['id'] + ':r'}]]
    head = 'GERBANG ' + str(gate) + '\n'
    return tg_video(video_path, head + text, kb) if video_path else tg_send(head + text, kb)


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
        if data.startswith('del:'):  # tombol Hapus pada video mode otomatis
            SB.table('content_items').update({'status': 'REJECTED'}).eq('id', data[4:]).execute()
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
