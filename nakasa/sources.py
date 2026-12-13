import urllib.parse
import requests, feedparser
from .common import UA


def wiki(lang, query, n=2, chars=5000):
    api = 'https://' + lang + '.wikipedia.org/w/api.php'
    hits = requests.get(api, headers=UA, timeout=30, params={
        'action': 'query', 'list': 'search', 'srsearch': query, 'srlimit': n, 'format': 'json'
    }).json()['query']['search']
    out = []
    for h in hits:
        pages = requests.get(api, headers=UA, timeout=30, params={
            'action': 'query', 'prop': 'extracts', 'explaintext': 1, 'exchars': chars,
            'titles': h['title'], 'format': 'json'
        }).json()['query']['pages']
        for pg in pages.values():
            title = pg['title']
            out.append({'title': title,
                        'url': 'https://' + lang + '.wikipedia.org/wiki/' + urllib.parse.quote(title.replace(' ', '_')),
                        'text': pg.get('extract', '')})
    return out


def gather_sources(topic, pillar):
    src = wiki('id', topic)
    if pillar != 'history' or len(src) < 2:
        src += wiki('en', topic)
    return src


def fetch_news(per_query=8):
    queries = ['teknologi Indonesia', 'kecerdasan buatan', 'gadget terbaru', 'sejarah Indonesia', 'startup Indonesia']
    items = []
    for q in queries:
        feed = feedparser.parse('https://news.google.com/rss/search?q=' + urllib.parse.quote(q) + '&hl=id&gl=ID&ceid=ID:id')
        for e in feed.entries[:per_query]:
            items.append({'query': q, 'title': e.title, 'link': e.link})
    return items
