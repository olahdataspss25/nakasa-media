"""Pembuat sampul: gambar penuh + judul yang terbaca (tidak raksasa) + watermark tipis."""
import os, re
from PIL import Image, ImageDraw, ImageFont

FONT = next((f for f in ('/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf',
                         '/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf') if os.path.exists(f)), None)
GOLD = (249, 168, 26)


def _font(size):
    return ImageFont.truetype(FONT, size) if FONT else ImageFont.load_default()


def crop_fill(img, size):
    """Isi seluruh bingkai: perbesar lalu potong bagian tengah (gambar persegi jadi 9:16 atau 4:5)."""
    w, h = size
    scale = max(w / img.width, h / img.height)
    img = img.resize((int(img.width * scale) + 1, int(img.height * scale) + 1), Image.LANCZOS)
    x, y = (img.width - w) // 2, (img.height - h) // 2
    return img.crop((x, y, x + w, y + h))


def _keyword(words):
    for i, w in enumerate(words):
        if re.search(r'\d', w):
            return i
    best = max(((len(re.sub(r'\W', '', w)), i) for i, w in enumerate(words)), default=(0, None))
    return best[1] if best[0] >= 5 else None


def _layout(draw, words, W):
    """Pilih ukuran huruf sedang (sekitar 4,5-5,6% lebar) agar judul muat paling banyak 3 baris."""
    max_w = int(W * 0.86)
    for pct in (0.056, 0.052, 0.048, 0.045, 0.042):
        font = _font(int(W * pct))
        lines, cur = [], []
        for w in words:
            if cur and draw.textlength(' '.join(cur + [w]), font=font) > max_w:
                lines.append(cur)
                cur = [w]
            else:
                cur.append(w)
        if cur:
            lines.append(cur)
        if len(lines) <= 3:
            return font, lines
    return font, lines[:3]


def make_cover(src, title, out, size, watermark='Nakasa.Med', brand='NAKASA FAKTA'):
    W, H = size
    img = crop_fill(Image.open(src).convert('RGB'), size)
    tall = H / W > 1.6
    bottom = H - (430 if tall else 200)  # jauh dari area yang tertutup tampilan aplikasi
    probe = ImageDraw.Draw(img)
    words = (title or '').strip().split()
    font, lines = _layout(probe, words, W)
    lh = int(font.size * 1.28)
    block_h = lh * len(lines)
    top = bottom - block_h

    # gradasi gelap di belakang judul agar terbaca di gambar apa pun
    ov = Image.new('RGBA', size, (0, 0, 0, 0))
    od = ImageDraw.Draw(ov)
    g0 = max(top - 170, 0)
    for y in range(g0, H):
        a = int(185 * min((y - g0) / max(bottom - g0, 1), 1.0))
        od.line([(0, y), (W, y)], fill=(0, 0, 0, a))

    # label kecil merek di atas judul
    bf = _font(int(W * 0.027))
    bw = int(od.textlength(brand, font=bf))
    bx, by = (W - bw) // 2, top - int(W * 0.075)
    od.rounded_rectangle([bx - 22, by - 8, bx + bw + 22, by + bf.size + 12], radius=24, fill=(0, 0, 0, 140))
    od.text((bx, by), brand, font=bf, fill=GOLD + (255,))

    # judul: satu kata kunci berwarna emas
    kw = _keyword(words)
    idx = 0
    y = top
    for line in lines:
        widths = [od.textlength(w, font=font) for w in line]
        space = od.textlength(' ', font=font)
        x = (W - (sum(widths) + space * (len(line) - 1))) / 2
        for w, wd in zip(line, widths):
            color = GOLD + (255,) if idx == kw else (255, 255, 255, 255)
            od.text((x, y), w, font=font, fill=color, stroke_width=max(2, int(font.size * 0.06)), stroke_fill=(0, 0, 0, 255))
            x += wd + space
            idx += 1
        y += lh

    # watermark tipis dan kecil di tengah bawah
    if watermark:
        wf = _font(int(W * 0.03))
        ww = od.textlength(watermark, font=wf)
        wy = H - (215 if tall else 80)
        od.text(((W - ww) / 2, wy), watermark, font=wf, fill=(255, 255, 255, 155), stroke_width=2, stroke_fill=(0, 0, 0, 90))

    Image.alpha_composite(img.convert('RGBA'), ov).convert('RGB').save(out, 'JPEG', quality=92)
    return out
