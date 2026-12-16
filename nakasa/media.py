import os, re, glob, base64, time, asyncio, subprocess
import requests, edge_tts
from .common import UA, QuotaExceeded

VOICE = os.getenv('TTS_VOICE') or 'id-ID-ArdiNeural'
RATE = os.getenv('TTS_RATE') or '+25%'
CF_ACCOUNT = os.getenv('CLOUDFLARE_ACCOUNT_ID', '')
CF_TOKEN = os.getenv('CLOUDFLARE_API_TOKEN', '')
SCENES_PER_IMAGE = max(1, int(os.getenv('SCENES_PER_IMAGE') or 5))  # hemat jatah gambar: 1 gambar untuk 2 adegan
Q = chr(39)  # tanda kutip tunggal, dipakai di dalam filter FFmpeg
# FontSize 8 = sekitar 53 piksel pada video 1080x1920; MarginV 55 = sekitar 370 piksel dari bawah
LAST_IMAGE_ERROR = ''
SUB_STYLE = ('FontName=DejaVu Sans,Bold=1,FontSize=8,Alignment=2,MarginV=55,Outline=3,Shadow=0,'
             'PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000')
ENC = ['-c:v', 'libx264', '-preset', 'veryfast', '-crf', '23', '-pix_fmt', 'yuv420p', '-an']
STYLE = ('flat 2D cartoon illustration, vector art style, bold clean outlines, bright cheerful colors, '
         'simple shapes, cute friendly characters, consistent children book cartoon style, '
         'no text, no letters, no numbers, no logos, no watermark, ')


def sh(cmd, cwd=None):
    subprocess.run(cmd, check=True, cwd=cwd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def duration(path):
    out = subprocess.check_output(['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
                                   '-of', 'default=nw=1:nk=1', path])
    return float(out.decode().strip())


def clean(text):
    return re.sub(r'\[[A-Z_]+\]', '', text).replace('  ', ' ').strip()  # buang penanda [JEDA] dll


def speak(text, mp3):
    asyncio.run(edge_tts.Communicate(text, VOICE, rate=RATE).save(mp3))


def download(url, dest):
    with requests.get(url, headers=UA, stream=True, timeout=120) as r:
        r.raise_for_status()
        with open(dest, 'wb') as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)


def cartoon_image(prompt, dest, seed):
    """Gambar kartun dari Cloudflare Workers AI (FLUX.1 schnell), gratis 10.000 neuron per hari."""
    global LAST_IMAGE_ERROR
    if not (CF_ACCOUNT and CF_TOKEN):
        LAST_IMAGE_ERROR = ('secret CLOUDFLARE_ACCOUNT_ID / CLOUDFLARE_API_TOKEN belum terbaca '
                            '(cek Secrets GitHub dan blok env di tick.yml)')
        return None
    url = ('https://api.cloudflare.com/client/v4/accounts/' + CF_ACCOUNT +
           '/ai/run/@cf/black-forest-labs/flux-1-schnell')
    payload = {'prompt': (STYLE + prompt)[:1900], 'steps': 5}  # model ini tidak menerima 'seed'
    for attempt in range(4):
        try:
            r = requests.post(url, headers={'Authorization': 'Bearer ' + CF_TOKEN}, timeout=120, json=payload)
            img = None
            if r.status_code == 200:
                img = (r.json().get('result') or {}).get('image')
            if img:
                with open(dest, 'wb') as f:
                    f.write(base64.b64decode(img))
                return {'kind': 'image', 'path': dest, 'source': 'Cloudflare Workers AI (FLUX.1 schnell)',
                        'license': 'AI-generated'}
            LAST_IMAGE_ERROR = 'Cloudflare HTTP ' + str(r.status_code) + ': ' + r.text[:250]
            if r.status_code == 429 and ('neurons' in r.text or '4006' in r.text):
                raise QuotaExceeded('jatah gambar harian Cloudflare habis (reset sekitar pukul 07:00 WIB)')
            # bila Cloudflare menolak sebuah parameter, buang parameter itu lalu coba lagi
            m = re.search(r"properties '/(\w+)'", r.text)
            if r.status_code == 400 and m and m.group(1) in payload and m.group(1) != 'prompt':
                payload.pop(m.group(1))
                continue
        except QuotaExceeded:
            raise
        except Exception as e:
            LAST_IMAGE_ERROR = 'Cloudflare error: ' + str(e)[:250]
        print('gambar gagal (percobaan %d): %s' % (attempt + 1, LAST_IMAGE_ERROR))
        time.sleep(6 * (attempt + 1))
    return None


def fetch_visual(scene, dest, seed=0):
    # semua visual harus kartun; bila gagal, pakai latar warna polos (tidak pernah foto asli)
    if scene.get('type') == 'cartoon' and scene.get('image_prompt'):
        return cartoon_image(scene['image_prompt'], dest + '.jpg', seed)
    return None


FONT = next((f for f in ('/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf',
                         '/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf') if os.path.exists(f)), '')


def wrap_headline(text, width=16):
    """Bersihkan dan bagi kata kunci menjadi maksimal 2 baris pendek."""
    text = re.sub(r'[^\w\s\-.,/&+$]', '', text or '').strip().upper()
    lines, cur = [], ''
    for w in text.split():
        if cur and len(cur) + 1 + len(w) > width:
            lines.append(cur)
            cur = w
        else:
            cur = (cur + ' ' + w).strip()
    if cur:
        lines.append(cur)
    return '\n'.join(lines[:2])


def headline_filter(txtfile):
    font = ('fontfile=' + FONT + ':') if FONT else ''
    return ('drawtext=' + font + 'textfile=' + txtfile + ':fontsize=64:fontcolor=white:'
            'box=1:boxcolor=black@0.55:boxborderw=24:line_spacing=10:x=(w-text_w)/2:y=100')


def make_segment(vis, d, out, headline=''):
    t = '%.2f' % d
    wd = os.path.dirname(out)
    hl = wrap_headline(headline)
    hfilter = ''
    if hl:  # teks ditulis ke file agar aman dari karakter khusus
        name = os.path.basename(out) + '.txt'
        with open(os.path.join(wd, name), 'w', encoding='utf-8') as f:
            f.write(hl)
        hfilter = headline_filter(name)
    if vis and vis['kind'] == 'image':
        # gambar kartun persegi di tengah atas, latar = gambar yang sama diburamkan, zoom pelan
        zp = ('zoompan=z=' + Q + 'min(1+0.0007*on,1.14)' + Q + ':x=' + Q + 'iw/2-(iw/zoom/2)' + Q +
              ':y=' + Q + 'ih/2-(ih/zoom/2)' + Q + ':d=1:s=1080x1080:fps=30')
        fc = ('[0:v]split=2[a][b];'
              '[a]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=30:4,eq=brightness=-0.1[bg];'
              '[b]scale=1620:1620:force_original_aspect_ratio=increase,crop=1620:1620,' + zp + '[fg];'
              '[bg][fg]overlay=0:260' + (',' + hfilter if hfilter else '') + ',format=yuv420p[v]')
        sh(['ffmpeg', '-y', '-loop', '1', '-framerate', '30', '-t', t, '-i', vis['path'],
            '-filter_complex', fc, '-map', '[v]'] + ENC + [out], cwd=wd)
    else:  # cadangan: latar warna brand
        vf = ['-vf', hfilter] if hfilter else []
        sh(['ffmpeg', '-y', '-f', 'lavfi', '-i', 'color=c=0x1b1f3b:s=1080x1920:r=30', '-t', t] + vf + ENC + [out], cwd=wd)


def concat(files, out):
    lst = out + '.txt'
    with open(lst, 'w') as f:
        f.write(''.join('file ' + os.path.abspath(p) + '\n' for p in files))
    sh(['ffmpeg', '-y', '-f', 'concat', '-safe', '0', '-i', lst, '-c', 'copy', out])


def ts(sec):
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return '%02d:%02d:%02d,%03d' % (h, m, int(s), int((s % 1) * 1000))


def chunk_words(text, n=6):
    """Pecah kalimat jadi potongan pendek (maks 6 kata) agar subtitle tidak menutupi layar."""
    chunks, cur = [], []
    for w in text.split():
        cur.append(w)
        if len(cur) >= n or (w[-1] in '.,!?;:' and len(cur) >= 3):
            chunks.append(' '.join(cur))
            cur = []
    if cur:
        if chunks and len(cur) < 3:
            chunks[-1] += ' ' + ' '.join(cur)
        else:
            chunks.append(' '.join(cur))
    return chunks


def srt_cues(text, start, d):
    chunks = chunk_words(text)
    total = sum(len(c) for c in chunks) or 1
    span, t, cues = d - 0.25, start, []
    for c in chunks:
        dur = span * len(c) / total
        cues.append((t, t + dur - 0.02, c))
        t += dur
    return cues


def mux(workdir):
    """Gabungkan video + suara + subtitle (+ musik bila ada) menjadi final.mp4."""
    vf = '[0:v]subtitles=subs.srt:force_style=' + Q + SUB_STYLE + Q + '[v]'
    music = sorted(glob.glob(os.path.join(os.path.dirname(__file__), '..', 'assets', 'music', '*.mp3')))
    cmd = ['ffmpeg', '-y', '-i', 'video.mp4', '-i', 'voice.wav']
    if music:  # musik latar sangat pelan di bawah suara
        cmd += ['-stream_loop', '-1', '-i', os.path.abspath(music[0])]
        fc = vf + ';[2:a]volume=0.07[m];[1:a][m]amix=inputs=2:duration=first:normalize=0[a]'
    else:
        fc = vf + ';[1:a]anull[a]'
    cmd += ['-filter_complex', fc, '-map', '[v]', '-map', '[a]', '-c:v', 'libx264', '-preset', 'veryfast',
            '-crf', '23', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '160k', '-shortest', 'final.mp4']
    sh(cmd, cwd=workdir)
    return workdir + '/final.mp4'


def render(scenes, visual_plan, workdir, seed=0):
    plan = {v['n']: v for v in visual_plan}
    items = []
    for i, sc in enumerate(scenes):  # 1) suara untuk tiap adegan
        text = clean(sc['text'])
        mp3, wav = workdir + '/a%d.mp3' % i, workdir + '/a%d.wav' % i
        speak(text, mp3)
        sh(['ffmpeg', '-y', '-i', mp3, '-af', 'apad=pad_dur=0.25', '-ar', '44100', '-ac', '2', wav])
        items.append({'n': sc['n'], 'text': text, 'wav': wav, 'd': duration(wav)})
    segs, cues, used, t = [], [], [], 0.0
    n_groups = (len(items) + SCENES_PER_IMAGE - 1) // SCENES_PER_IMAGE
    for g in range(n_groups):  # 2) satu gambar kartun untuk beberapa adegan berurutan
        group = items[g * SCENES_PER_IMAGE:(g + 1) * SCENES_PER_IMAGE]
        spec = plan.get(group[0]['n'], {})
        vis = fetch_visual(spec, workdir + '/m%d' % g, seed)
        if vis:
            used.append(vis)
        elif g == 0 and spec.get('type') == 'cartoon':
            raise RuntimeError('Gambar kartun gagal dibuat: ' + LAST_IMAGE_ERROR)  # jangan render video kosong
        seg = workdir + '/v%d.mp4' % g
        make_segment(vis, sum(x['d'] for x in group), seg, spec.get('on_screen_text', ''))
        segs.append(seg)
        for x in group:
            cues += srt_cues(x['text'], t, x['d'])
            t += x['d']
    if len(used) < max(1, n_groups // 2):  # terlalu banyak potongan tanpa gambar
        raise RuntimeError('Gambar kartun gagal dibuat: hanya %d dari %d (%s)' % (len(used), n_groups, LAST_IMAGE_ERROR))
    concat(segs, workdir + '/video.mp4')
    concat([x['wav'] for x in items], workdir + '/voice.wav')
    with open(workdir + '/subs.srt', 'w', encoding='utf-8') as f:
        f.write('\n'.join('%d\n%s --> %s\n%s\n' % (i + 1, ts(a), ts(b), c) for i, (a, b, c) in enumerate(cues)))
    return mux(workdir), used
