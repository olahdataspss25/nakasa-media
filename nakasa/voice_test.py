"""Alat uji suara: membuat contoh suara lalu mengirimnya ke Telegram. Dijalankan lewat workflow voice_test."""
import os, asyncio
import requests, edge_tts

rate = os.getenv('RATE') or '+8%'
pitch = os.getenv('PITCH') or '+0Hz'
voice = os.getenv('VOICE') or 'id-ID-ArdiNeural'
text = os.getenv('TEXT') or ('Bayangin kamu lagi jalan di kota, terus lihat gedung setinggi delapan ratus meter. '
                             'Nah, gedung sebesar itu ternyata sengaja dibuat bisa goyang, lho.')
asyncio.run(edge_tts.Communicate(text, voice, rate=rate, pitch=pitch).save('sample.mp3'))
with open('sample.mp3', 'rb') as f:
    r = requests.post('https://api.telegram.org/bot' + os.environ['TELEGRAM_BOT_TOKEN'] + '/sendAudio', timeout=120,
                      data={'chat_id': os.environ['TELEGRAM_CHAT_ID'], 'title': 'Tes suara',
                            'caption': 'Tes suara | kecepatan ' + rate + ' | nada ' + pitch + ' | ' + voice},
                      files={'audio': f})
print(r.status_code, r.text[:200])
