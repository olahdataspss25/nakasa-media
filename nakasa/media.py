import os, re, glob, asyncio, subprocess
import requests, edge_tts
from .common import UA

VOICE = os.getenv('TTS_VOICE') or 'id-ID-ArdiNeural'
RATE = os.getenv('TTS_RATE') or '+5%'
PEXELS = os.getenv('PEXELS_API_KEY', '')
PIXABAY = os.getenv('PIXABAY_API_KEY', '')
Q = chr(39)  # tanda kutip tunggal, dipakai di dalam filter FFmpeg
SUB_STYLE = ('FontName=DejaVu Sans,Bold=1,FontSize=12,Alignment=2,MarginV=45,Outline=2,Shadow=0,'
             'PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000')
ENC = ['-c:v', 'libx264', '-preset', 'veryfast', '-crf', '23', '-pix_fmt', 'yuv420p', '-an']
SCALE = 'scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1,fps=30,format=yuv420p'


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


def pexels_clip(query, dest):
    if not PEXELS:
        return None
    r = requests.get('https://api.pexels.com/videos/search', headers={'Authorization': PEXELS},
                     params={'query': query, 'orientation': 'portrait', 'per_page': 8}, timeout=30).json()
    for v in r.get('videos', []):
        files = [f for f in v['video_files']
                 if f.get('file_type') == 'video/mp4' and f['height'] >= 1280 and f['height'] > f['width']]
        if files:
            f = min(files, key=lambda x: x['height'])
            download(f['link'], dest)
            return {'kind': 'video', 'path': dest, 'source': v['url'], 'license': 'Pexels License'}
    return None


def pixabay_clip(query, dest):
    if not PIXABAY:
        return None
    r = requests.get('https://pixabay.com/api/videos/', timeout=30,
                     params={'key': PIXABAY, 'q': query, 'per_page': 10}).json()
    for v in r.get('hits', []):
        for size in ('large', 'medium'):
            f = v.get('videos', {}).get(size, {})
            if f.get('url') and f.get('height', 0) >= 720:
                download(f['url'], dest)
                return {'kind': 'video', 'path': dest, 'source': v['pageURL'],
                        'license': 'Pixabay Content License'}
    return None


def commons_image(query, dest):
    r = requests.get('https://commons.wikimedia.org/w/api.php', headers=UA, timeout=30, params={
        'action': 'query', 'generator': 'search', 'gsrsearch': query + ' filetype:bitmap', 'gsrnamespace': 6,
        'gsrlimit': 10, 'prop': 'imageinfo', 'iiprop': 'url|extmetadata|mime', 'iiurlwidth': 1600, 'format': 'json'}).json()
    for p in r.get('query', {}).get('pages', {}).values():
        ii = p['imageinfo'][0]
        lic = ii.get('extmetadata', {}).get('LicenseShortName', {}).get('value', '')
        if ii['mime'] in ('image/jpeg', 'image/png') and re.search(r'public domain|cc0', lic, re.I):
            download(ii.get('thumburl') or ii['url'], dest)
            return {'kind': 'image', 'path': dest, 'source': ii['descriptionurl'], 'license': lic}
    return None


def fetch_visual(scene, dest):
    try:
        if scene.get('type') == 'stock_video':
            q = scene['prompt_or_query']
            return pexels_clip(q, dest + '.mp4') or pixabay_clip(q, dest + '.mp4')
        if scene.get('type') == 'archive_image':
            return commons_image(scene['prompt_or_query'], dest + '.jpg')
    except Exception as e:
        print('visual gagal, pakai kartu teks:', e)
    return None


def make_segment(vis, d, out):
    t = '%.2f' % d
    if vis and vis['kind'] == 'video':
        sh(['ffmpeg', '-y', '-stream_loop', '-1', '-i', vis['path'], '-t', t, '-vf', SCALE] + ENC + [out])
    elif vis and vis['kind'] == 'image':
        frames = int(d * 30) + 1
        zp = ('zoompan=z=' + Q + 'min(zoom+0.0006,1.12)' + Q + ':x=' + Q + 'iw/2-(iw/zoom/2)' + Q +
              ':y=' + Q + 'ih/2-(ih/zoom/2)' + Q + ':d=' + str(frames) + ':s=1080x1920:fps=30')
        vf = 'scale=1620:2880:force_original_aspect_ratio=increase,crop=1620:2880,' + zp + ',format=yuv420p'
        sh(['ffmpeg', '-y', '-i', vis['path'], '-vf', vf, '-t', t] + ENC + [out])
    else:  # cadangan: latar warna brand (teks ditampilkan oleh subtitle)
        sh(['ffmpeg', '-y', '-f', 'lavfi', '-i', 'color=c=0x1b1f3b:s=1080x1920:r=30', '-t', t] + ENC + [out])


def concat(files, out):
    lst = out + '.txt'
    with open(lst, 'w') as f:
        f.write(''.join('file ' + os.path.abspath(p) + '\n' for p in files))
    sh(['ffmpeg', '-y', '-f', 'concat', '-safe', '0', '-i', lst, '-c', 'copy', out])


def ts(sec):
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return '%02d:%02d:%02d,%03d' % (h, m, int(s), int((s % 1) * 1000))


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


def render(scenes, visual_plan, workdir):
    plan = {v['n']: v for v in visual_plan}
    segs, wavs, srt, used, t = [], [], [], [], 0.0
    for i, sc in enumerate(scenes):
        text = clean(sc['text'])
        mp3, wav, seg = workdir + '/a%d.mp3' % i, workdir + '/a%d.wav' % i, workdir + '/v%d.mp4' % i
        speak(text, mp3)
        sh(['ffmpeg', '-y', '-i', mp3, '-af', 'apad=pad_dur=0.25', '-ar', '44100', '-ac', '2', wav])
        d = duration(wav)
        vis = fetch_visual(plan.get(sc['n'], {}), workdir + '/m%d' % i)
        if vis:
            used.append(vis)
        make_segment(vis, d, seg)
        srt.append('%d\n%s --> %s\n%s\n' % (i + 1, ts(t), ts(t + d - 0.1), text))
        t += d
        segs.append(seg)
        wavs.append(wav)
    concat(segs, workdir + '/video.mp4')
    concat(wavs, workdir + '/voice.wav')
    with open(workdir + '/subs.srt', 'w', encoding='utf-8') as f:
        f.write('\n'.join(srt))
    return mux(workdir), used
