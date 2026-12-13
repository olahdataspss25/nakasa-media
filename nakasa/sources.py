import urllib.parse
import requests, feedparser
from .common import UA


def wiki(lang, query, n=2, chars=5000):
    api = 'https://' + lang + '.wikipedia.org/w/api.php'
    hits = requests.get(api, headers=UA, timeout=30, params={
        'action': 'query', 'list': 'search', 'srsearch': query, 'srlimit': n, 'format': 'json'
    }).json().get('query', {}).get('search', [])
    out = []
    for h in hits:
        pages = requests.get(api, headers=UA, timeout=30, params={
            'action': 'query', 'prop': 'extracts', 'explaintext': 1, 'exchars': chars,
            'titles': h['title'], 'format': 'json'
        }).json().get('query', {}).get('pages', {})
        for pg in pages.values():
            title = pg['title']
            out.append({'title': title,
                        'url': 'https://' + lang + '.wikipedia.org/wiki/' + urllib.parse.quote(title.replace(' ', '_')),
                        'text': pg.get('extract', '')})
    return out


def gather_sources(topic, pillar, queries=None):
    # queries: kata kunci pendek dari agent search_query ({'id': [...], 'en': [...]})
    src = []
    try:
        if queries:
            for q in (queries.get('id') or [])[:3]:
                src += wiki('id', q, n=1, chars=4000)
            for q in (queries.get('en') or [])[:2]:
                src += wiki('en', q, n=1, chars=4000)
        if len(src) < 2:  # cadangan: pakai judul topik
            src += wiki('id', topic) + wiki('en', topic)
    except Exception as e:
        print('pencarian sumber bermasalah:', e)
    seen, out = set(), []
    for s in src:
        if s['url'] not in seen and len(s['text']) > 200:
            seen.add(s['url'])
            out.append(s)
    return out[:6]


def fetch_news(per_query=8):
    queries = ['teknologi Indonesia', 'kecerdasan buatan', 'gadget terbaru', 'sejarah Indonesia', 'startup Indonesia']
    items = []
    for q in queries:
        feed = feedparser.parse('https://news.google.com/rss/search?q=' + urllib.parse.quote(q) + '&hl=id&gl=ID&ceid=ID:id')
        for e in feed.entries[:per_query]:
            items.append({'query': q, 'title': e.title, 'link': e.link})
    return items
