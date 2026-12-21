import os, re, glob, base64, time, asyncio, subprocess
import requests, edge_tts
from .common import UA, QuotaExceeded
from .cover import make_cover

VOICE = os.getenv('TTS_VOICE') or 'id-ID-ArdiNeural'
RATE = os.getenv('TTS_RATE') or '+15%'
PITCH = os.getenv('TTS_PITCH') or '+8Hz'  # nada suara, contoh '-8Hz' lebih berat, '+6Hz' lebih ringan
TARGET_SEC = float(os.getenv('TARGET_SECONDS') or 60)  # durasi video yang dituju
COVER_SEC = float(os.getenv('COVER_SEC') or 0.4)  # sampul singkat di awal video (0 = matikan)
WATERMARK = re.sub(r'[^\w. ]', '', os.getenv('WATERMARK_TEXT') or 'Nakasa.Med') or 'Nakasa.Med'
VOICE_SHIFT = float(os.getenv('TTS_SHIFT') or 1.0)  # 1.0 = suara asli; 1.10-1.30 membuat suara terdengar lebih kecil (anak)
CF_ACCOUNT = os.getenv('CLOUDFLARE_ACCOUNT_ID', '')
CF_TOKEN = os.getenv('CLOUDFLARE_API_TOKEN', '')
SCENES_PER_IMAGE = max(1, int(os.getenv('SCENES_PER_IMAGE') or 2))  # hemat jatah gambar: 1 gambar untuk 2 adegan
Q = chr(39)  # tanda kutip tunggal, dipakai di dalam filter FFmpeg
LAST_IMAGE_ERROR = ''
ENC = ['-c:v', 'libx264', '-preset', 'veryfast', '-crf', '23', '-pix_fmt', 'yuv420p', '-an']
# Gaya visual seragam: animasi 3D diorama low-poly (bukan foto asli, bukan 2D)
STYLE = ('stylized 3D render, low-poly diorama style, aerial cinematic view, soft natural lighting, '
         'vibrant clean colors, simple geometric shapes, miniature world look, consistent 3D animation style, '
         'main subject centered in the frame with simple background extending to the edges, no text, no letters, no numbers, no logos, no watermark, ')
HIGHLIGHT = '&H1AA8F9&'  # kuning-oranye (format ASS: BGR)


def sh(cmd, cwd=None):
    subprocess.run(cmd, check=True, cwd=cwd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def duration(path):
    out = subprocess.check_output(['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
                                   '-of', 'default=nw=1:nk=1', path])
    return float(out.decode().strip())


def image_size(path):
    out = subprocess.check_output(['ffprobe', '-v', 'error', '-select_streams', 'v:0',
                                   '-show_entries', 'stream=width,height', '-of', 'csv=p=0:s=x', path])
    w, h = out.decode().strip().split('x')
    return int(w), int(h)


def clean(text):
    text = re.sub(r'\[[A-Z_]+\]', '', text).replace('  ', ' ').strip()  # buang penanda [JEDA] dll
    # pengaman gaya bahasa anak kecil: penonton dipanggil 'kakak', bukan 'kamu'
    text = re.sub(r'\bkamu\b', 'kakak', text)
    text = re.sub(r'\bKamu\b', 'Kakak', text)
    text = re.sub(r'[*#_~`<>{}\[\]|\\^]', ' ', text)  # karakter yang bisa membuat mesin suara error
    text = re.sub(r'\s+', ' ', text).strip()
    text = re.sub(r'\bkalian\b', 'kakak semua', text)
    text = re.sub(r'\bKalian\b', 'Kakak semua', text)
    return text


def speak(text, mp3):
    asyncio.run(edge_tts.Communicate(text, VOICE, rate=RATE, pitch=PITCH).save(mp3))


def download(url, dest):
    with requests.get(url, headers=UA, stream=True, timeout=120) as r:
        r.raise_for_status()
        with open(dest, 'wb') as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)


def cartoon_image(prompt, dest, seed):
    """Gambar 3D diorama dari Cloudflare Workers AI (FLUX.1 schnell), gratis 10.000 neuron per hari."""
    global LAST_IMAGE_ERROR
    if not (CF_ACCOUNT and CF_TOKEN):
        LAST_IMAGE_ERROR = ('secret CLOUDFLARE_ACCOUNT_ID / CLOUDFLARE_API_TOKEN belum terbaca '
                            '(cek Secrets GitHub dan blok env di tick.yml)')
        return None
    url = ('https://api.cloudflare.com/client/v4/accounts/' + CF_ACCOUNT +
           '/ai/run/@cf/black-forest-labs/flux-1-schnell')
    # model ini tidak menerima ukuran (width/height) atau seed; hanya prompt dan steps
    payload = {'prompt': (STYLE + prompt)[:1900], 'steps': 5}
    fails = 0
    for _ in range(8):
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
            # bila Cloudflare menolak parameter tertentu, buang SEMUA parameter yang disebut lalu coba lagi
            bad = [x for x in re.findall(r"'/(\w+)'", r.text) if x in payload and x != 'prompt']
            if r.status_code == 400 and bad:
                for x in bad:
                    payload.pop(x)
                continue
        except QuotaExceeded:
            raise
        except Exception as e:
            LAST_IMAGE_ERROR = 'Cloudflare error: ' + str(e)[:250]
        fails += 1
        print('gambar gagal (percobaan %d): %s' % (fails, LAST_IMAGE_ERROR))
        if fails >= 3:
            break
        time.sleep(6 * fails)
    return None


def fetch_visual(scene, dest, seed=0):
    # semua visual harus 3D diorama; bila gagal, pakai latar warna polos (tidak pernah foto asli)
    if scene.get('type') == 'cartoon' and scene.get('image_prompt'):
        return cartoon_image(scene['image_prompt'], dest + '.jpg', seed)
    return None


FONT = next((f for f in ('/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf',
                         '/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf') if os.path.exists(f)), '')


def wrap_headline(text, width=14):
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
    # judul emas di bagian atas, tanpa kotak, dengan garis tepi hitam
    font = ('fontfile=' + FONT + ':') if FONT else ''
    return ('drawtext=' + font + 'textfile=' + txtfile + ':fontsize=88:fontcolor=0xF2D58A:'
            'borderw=6:bordercolor=black:line_spacing=12:x=(w-text_w)/2:y=190')


def watermark_filter():
    # tipis dan kecil di tengah bawah, di atas area yang biasanya tertutup keterangan aplikasi
    font = ('fontfile=' + FONT + ':') if FONT else ''
    return ('drawtext=' + font + 'text=' + WATERMARK + ':fontsize=34:fontcolor=white@0.6:'
            'borderw=2:bordercolor=black@0.35:x=(w-text_w)/2:y=h-215')


ORBIT = (os.getenv('ORBIT') or '1') != '0'  # '0' untuk mematikan efek orbit 3D


def orbit_filter(left, frames, amp):
    """Perspektif bertahap: satu sisi gambar terasa mendekat seperti kamera mengitari diorama."""
    d = Q + 'min(on/' + str(max(frames, 1)) + ',1)*' + str(amp) + Q
    e = Q + 'H-min(on/' + str(max(frames, 1)) + ',1)*' + str(amp) + Q
    if left:
        pts = 'x0=0:y0=' + d + ':x1=W:y1=0:x2=0:y2=' + e + ':x3=W:y3=H'
    else:
        pts = 'x0=0:y0=0:x1=W:y1=' + d + ':x2=0:y2=H:x3=W:y3=' + e
    return 'perspective=' + pts + ':eval=frame:interpolation=linear'


def motion(kind, frames):
    """Gerak kamera bervariasi per potongan: zoom masuk, zoom keluar, geser kanan, geser kiri."""
    k = kind % 4  # 0 zoom masuk, 1 zoom keluar, 2 geser kanan, 3 geser kiri
    cx, cy = 'iw/2-(iw/zoom/2)', 'ih/2-(ih/zoom/2)'
    if k == 0:
        z, x, y = 'min(1+0.0007*on,1.14)', cx, cy
    elif k == 1:
        z, x, y = 'max(1.14-0.0007*on,1)', cx, cy
    elif k == 2:
        z, x, y = '1.12', '(iw-iw/zoom)*on/' + str(max(frames, 1)), cy
    else:
        z, x, y = '1.12', '(iw-iw/zoom)*(1-on/' + str(max(frames, 1)) + ')', cy
    return 'z=' + Q + z + Q + ':x=' + Q + x + Q + ':y=' + Q + y + Q


def make_segment(vis, d, out, headline='', kind=0):
    t = '%.2f' % d
    wd = os.path.dirname(out)
    frames = int(d * 30)
    hl = wrap_headline(headline)
    hfilter = ''
    if hl:  # teks ditulis ke file agar aman dari karakter khusus
        name = os.path.basename(out) + '.txt'
        with open(os.path.join(wd, name), 'w', encoding='utf-8') as f:
            f.write(hl)
        hfilter = headline_filter(name)
    extra = (',' + hfilter) if hfilter else ''
    if vis and vis['kind'] == 'image':
        w, h = image_size(vis['path'])
        k = kind % 6  # 0-3 gerak biasa, 4-5 orbit 3D (kiri/kanan)
        orbit = ORBIT and k >= 4
        mk = 0 if k >= 4 else k
        # LAYAR PENUH 9:16: gambar persegi dipotong bagian tengahnya lalu diperbesar
        pre = '' if h >= w * 1.4 else 'crop=trunc(ih*9/16/2)*2:ih,'
        persp = (',' + orbit_filter(k == 4, frames, 130)) if orbit else ''
        fc = ('[0:v]' + pre + 'scale=1620:2880:flags=lanczos:force_original_aspect_ratio=increase,crop=1620:2880,'
              'zoompan=' + motion(mk, frames) + ':d=1:s=1080x1920:fps=30' + persp + extra + ',format=yuv420p[v]')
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


def ats(sec):
    cs = int(round(sec * 100))
    h, rem = divmod(cs, 360000)
    m, rem = divmod(rem, 6000)
    s, c = divmod(rem, 100)
    return '%d:%02d:%02d.%02d' % (h, m, s, c)


def chunk_words(text, n=4):
    """Pecah kalimat jadi potongan pendek (maks 4 kata) seperti teks cepat di video referensi."""
    chunks, cur = [], []
    for w in text.split():
        cur.append(w)
        if len(cur) >= n or (w[-1] in '.,!?;:' and len(cur) >= 2):
            chunks.append(' '.join(cur))
            cur = []
    if cur:
        if chunks and len(cur) < 2:
            chunks[-1] += ' ' + ' '.join(cur)
        else:
            chunks.append(' '.join(cur))
    return chunks


def highlight(chunk):
    """Warnai satu kata kunci (angka, atau kata terpanjang) dengan kuning-oranye."""
    words = chunk.split()
    idx = next((k for k, w in enumerate(words) if re.search(r'\d', w)), None)
    if idx is None:
        best = max((len(re.sub(r'\W', '', w)), k) for k, w in enumerate(words))
        if best[0] >= 5:
            idx = best[1]
    if idx is not None:
        words[idx] = '{\\c' + HIGHLIGHT + '}' + words[idx] + '{\\c&HFFFFFF&}'
    return ' '.join(words)


def sub_cues(text, start, d):
    chunks = chunk_words(text)
    total = sum(len(c) for c in chunks) or 1
    span, t, cues = d - 0.25, start, []
    for c in chunks:
        dur = span * len(c) / total
        cues.append((t, t + dur - 0.02, c))
        t += dur
    return cues


ASS_HEAD = '''[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,DejaVu Sans,66,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,6,0,2,70,70,560,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
'''


def write_ass(path, cues, off=0.0):
    with open(path, 'w', encoding='utf-8') as f:
        f.write(ASS_HEAD)
        for a, b, c in cues:
            f.write('Dialogue: 0,%s,%s,Default,,0,0,0,,%s\n' % (ats(a + off), ats(b + off), highlight(c)))


def mux(workdir):
    """Gabungkan video + suara + subtitle (+ musik bila ada) menjadi final.mp4."""
    vf = '[0:v]subtitles=subs.ass,' + watermark_filter() + '[v]'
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


def render(scenes, visual_plan, workdir, seed=0, cover_prompt='', cover_title=''):
    plan = {v['n']: v for v in visual_plan}
    scenes = [dict(sc, n=sc.get('n', i + 1)) for i, sc in enumerate(scenes) if re.search(r'\w', clean(sc.get('text') or ''))]
    if not scenes:
        raise RuntimeError('Naskah tidak memiliki adegan bertulisan')
    raw = []
    for i, sc in enumerate(scenes):  # 1) suara untuk tiap adegan
        text = clean(sc['text'])
        mp3 = workdir + '/a%d.mp3' % i
        speak(text, mp3)
        raw.append({'n': sc['n'], 'text': text, 'mp3': mp3, 'raw': duration(mp3)})
    # 2) paskan kecepatan bicara agar total mendekati TARGET_SEC (hanya dalam batas wajar 0.9x sampai 1.18x)
    pad = 0.25
    f = sum(x['raw'] for x in raw) / max(TARGET_SEC - pad * len(raw), 1)
    f = min(max(f, 0.9), 1.18)
    items = []
    for i, x in enumerate(raw):
        wav = workdir + '/a%d.wav' % i
        af = 'atempo=%.3f' % f
        if abs(VOICE_SHIFT - 1.0) > 0.001:  # naikkan nada dan warna suara tanpa mengubah durasi
            af += ',aresample=44100,asetrate=%d,aresample=44100,atempo=%.4f' % (int(44100 * VOICE_SHIFT), 1.0 / VOICE_SHIFT)
        af += ',apad=pad_dur=%.2f' % pad
        sh(['ffmpeg', '-y', '-i', x['mp3'], '-af', af, '-ar', '44100', '-ac', '2', wav])
        items.append({'n': x['n'], 'text': x['text'], 'wav': wav, 'd': duration(wav)})
    segs, cues, used, t = [], [], [], 0.0
    n_groups = (len(items) + SCENES_PER_IMAGE - 1) // SCENES_PER_IMAGE
    for g in range(n_groups):  # 2) satu gambar untuk beberapa adegan berurutan
        group = items[g * SCENES_PER_IMAGE:(g + 1) * SCENES_PER_IMAGE]
        spec = plan.get(group[0]['n'], {})
        vis = fetch_visual(spec, workdir + '/m%d' % g, seed)
        if vis:
            used.append(vis)
        elif g == 0 and spec.get('type') == 'cartoon':
            raise RuntimeError('Gambar gagal dibuat: ' + LAST_IMAGE_ERROR)  # jangan render video kosong
        seg = workdir + '/v%d.mp4' % g
        make_segment(vis, sum(x['d'] for x in group), seg, spec.get('on_screen_text', ''), g)
        segs.append(seg)
        for x in group:
            cues += sub_cues(x['text'], t, x['d'])
            t += x['d']
    if len(used) < max(1, n_groups // 2):  # terlalu banyak potongan tanpa gambar
        raise RuntimeError('Gambar gagal dibuat: hanya %d dari %d (%s)' % (len(used), n_groups, LAST_IMAGE_ERROR))
    covers, off = {}, 0.0
    if cover_title:  # sampul: gambar lucu khusus (cadangan: gambar pertama) + judul + watermark
        src = None
        if cover_prompt:
            try:
                v = cartoon_image(cover_prompt, workdir + '/cover_src.jpg', seed)
                src = v['path'] if v else None
            except QuotaExceeded:
                src = None
        if not src and used:
            src = used[0]['path']
        if src:
            covers['story'] = make_cover(src, cover_title, workdir + '/sampul_cerita.jpg', (1080, 1920), WATERMARK)
            covers['post'] = make_cover(src, cover_title, workdir + '/sampul_postingan.jpg', (1080, 1350), WATERMARK)
            covers['_src'] = src
    wavs = [x['wav'] for x in items]
    if covers and COVER_SEC > 0:  # sampul singkat sebagai bingkai pertama video
        cseg, csil = workdir + '/cover.mp4', workdir + '/cover.wav'
        # versi tanpa watermark karena watermark video ditambahkan saat penggabungan akhir
        make_cover(covers['_src'], cover_title, workdir + '/sampul_video.jpg', (1080, 1920), '')
        sh(['ffmpeg', '-y', '-loop', '1', '-framerate', '30', '-t', '%.2f' % COVER_SEC, '-i', workdir + '/sampul_video.jpg',
            '-vf', 'scale=1080:1920,format=yuv420p'] + ENC + [cseg])
        sh(['ffmpeg', '-y', '-f', 'lavfi', '-i', 'anullsrc=r=44100:cl=stereo', '-t', '%.2f' % COVER_SEC, csil])
        segs.insert(0, cseg)
        wavs.insert(0, csil)
        off = COVER_SEC
    concat(segs, workdir + '/video.mp4')
    concat(wavs, workdir + '/voice.wav')
    write_ass(workdir + '/subs.ass', cues, off)
    covers.pop('_src', None)
    return mux(workdir), used, covers
