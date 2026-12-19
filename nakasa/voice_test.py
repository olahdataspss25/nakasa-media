"""Alat uji suara: membuat contoh suara lalu mengirimnya ke Telegram. Dijalankan lewat workflow voice_test."""
import os, asyncio, subprocess
import requests, edge_tts

rate = os.getenv('RATE') or '+8%'
pitch = os.getenv('PITCH') or '+0Hz'
voice = os.getenv('VOICE') or 'id-ID-ArdiNeural'
shift = float(os.getenv('SHIFT') or 1.0)
text = os.getenv('TEXT') or ('Kak, gedung setinggi delapan ratus meter ini ternyata sengaja dibuat bisa goyang. '
                             'Aku sampai melongo waktu tahu alasannya.')
asyncio.run(edge_tts.Communicate(text, voice, rate=rate, pitch=pitch).save('sample.mp3'))
out = 'sample.mp3'
if abs(shift - 1.0) > 0.001:  # geser nada seperti di robot sebenarnya
    out = 'sample_shift.mp3'
    af = 'aresample=44100,asetrate=%d,aresample=44100,atempo=%.4f' % (int(44100 * shift), 1.0 / shift)
    subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-i', 'sample.mp3', '-af', af, out], check=True)
with open(out, 'rb') as f:
    r = requests.post('https://api.telegram.org/bot' + os.environ['TELEGRAM_BOT_TOKEN'] + '/sendAudio', timeout=120,
                      data={'chat_id': os.environ['TELEGRAM_CHAT_ID'], 'title': 'Tes suara',
                            'caption': 'Tes suara | ' + voice + ' | kecepatan ' + rate + ' | nada ' + pitch + ' | geser ' + str(shift)},
                      files={'audio': f})
print(r.status_code, r.text[:200])
