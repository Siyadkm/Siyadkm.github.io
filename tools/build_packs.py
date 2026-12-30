"""Turns everything in sticker-upload/ into packs in stickers/ and rewrites stickers/packs.json.

A pack is a ZIP file, a folder, or a set of loose files (then the commit message is the pack name).
Name it "Pack name" or "Pack name by Maker". Inside: videos, GIFs or pictures; a sound with the
same file name is attached to the picture, otherwise a video keeps its own sound.
"""
import hashlib, io, json, os, re, shutil, subprocess, sys, tempfile, zipfile
from pathlib import Path
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

ROOT = Path(__file__).resolve().parent.parent
UP, OUT = ROOT / 'sticker-upload', ROOT / 'stickers'
VIDEO, STILL, SOUND = {'.mp4', '.mov', '.webm', '.mkv', '.3gp'}, {'.png', '.jpg', '.jpeg', '.webp', '.gif'}, {'.mp3', '.m4a', '.opus', '.ogg', '.wav', '.aac', '.amr'}
MAXS, N = 10, 512
log = []

def run(*a): return subprocess.run([str(x) for x in a], capture_output=True)

def has_audio(f): return b'audio' in run('ffprobe', '-v', 'error', '-show_entries', 'stream=codec_type', '-of', 'csv=p=0', f).stdout

def square(im, photo):
    im = ImageOps.exif_transpose(im).convert('RGBA')
    im = ImageOps.contain(im, (N, N) if im.size == (N, N) else (N - 32, N - 32), Image.LANCZOS)
    if photo:
        m = Image.new('L', im.size, 0); ImageDraw.Draw(m).rounded_rectangle((0, 0, im.width - 1, im.height - 1), 44, fill=255); im.putalpha(m)
    c = Image.new('RGBA', (N, N), (0, 0, 0, 0)); c.paste(im, ((N - im.width) // 2, (N - im.height) // 2)); return c

def opaque(im): return im.convert('RGBA').getchannel('A').getextrema()[0] == 255

def read(f, tmp):
    """-> (frames, milliseconds per frame)"""
    if f.suffix.lower() in VIDEO:
        d = Path(tempfile.mkdtemp(dir=tmp)); run('ffmpeg', '-v', 'error', '-t', MAXS, '-i', f, '-vf', 'fps=12,scale=512:512:force_original_aspect_ratio=decrease', d / '%04d.png')
        fr = [square(Image.open(p), True) for p in sorted(d.glob('*.png'))]; return fr, [83] * len(fr)
    im = Image.open(f); n = getattr(im, 'n_frames', 1); fr, ms, tot = [], [], 0
    for i in range(n):
        im.seek(i); im.load(); d = max(int(im.info.get('duration', 80) or 80), 20)
        if n > 1 and tot + d > MAXS * 1000: break
        fr.append(square(im.copy(), opaque(im))); ms.append(d); tot += d
    return fr, ms

def wiggle(im):
    """Still picture inside a moving pack: WhatsApp wants every sticker in it to move."""
    return [im.rotate(a, Image.BICUBIC) for a in (0, 2.5, 4, 2.5, 0, -2.5, -4, -2.5)], [90] * 8

FONT = ImageFont.truetype(str(Path(__file__).with_name('font.ttf')), 38)

def stamp(im):
    im = im.copy(); box = im.getbbox() or (0, 0, N, N)
    y = box[3] - 20 if box[3] - box[1] > 100 and opaque(im.crop((N // 2 - 60, box[3] - 40, N // 2 + 60, box[3] - 8))) else N - 14
    ImageDraw.Draw(im).text((N // 2, y), 'Sticker Lokam', font=FONT, anchor='ms', fill='#fff', stroke_width=4, stroke_fill='#18212b'); return im

def webp(fr, ms, moving):
    limit = (490 if moving else 98) * 1024
    for step, soft in ((1, 1), (1, .7), (2, .7), (2, .5), (3, .5), (4, .4)):
        f = fr[::step]; d = [sum(ms[i:i + step]) for i in range(0, len(ms), step)]
        if len(f) < 2 and moving: break
        if soft < 1: f = [x.resize((int(N * soft),) * 2, Image.LANCZOS).resize((N, N), Image.BICUBIC) for x in f]
        f = [stamp(x) for x in f]
        for q in (85, 70, 50, 32, 18):
            b = io.BytesIO()
            if moving: f[0].save(b, 'WEBP', save_all=True, append_images=f[1:], duration=d, loop=0, quality=q, method=4)
            else: f[0].save(b, 'WEBP', quality=q, method=6)
            if b.tell() <= limit: return b.getvalue()
    raise ValueError('too big even at the lowest quality')

def sound(f, tmp):
    """-> (opus bytes, seconds, bars for the player)"""
    o = Path(tmp) / 's.opus'; o.unlink(missing_ok=True)
    r = run('ffmpeg', '-v', 'error', '-y', '-i', f, '-t', MAXS - .1, '-vn', '-ac', 1, '-af', 'loudnorm,aresample=48000:async=1:first_pts=0', '-c:a', 'libopus', '-b:a', '40k', '-map_metadata', -1, o)
    if r.returncode or not o.exists() or o.stat().st_size > 256 * 1024: raise ValueError('sound could not be read')
    x = np.abs(np.frombuffer(run('ffmpeg', '-v', 'error', '-i', o, '-f', 's16le', '-ac', 1, '-ar', 8000, '-').stdout, '<i2').astype(float))
    if len(x) < 400: raise ValueError('sound is empty')
    p = np.array([np.sqrt((c ** 2).mean()) for c in np.array_split(x, 40)]); p = p / max(p.max(), 1)
    return o.read_bytes(), round(len(x) / 8000, 2), [int(v) for v in np.clip(p ** .7 * 100, 8, 100)]

def clean(s): return re.sub(r'\s+', ' ', s.replace('_', ' ')).strip()[:100]

def build(title, src, tmp):
    m = re.match(r'(.+?)\s+by\s+(.+)$', clean(title), re.I); name, by = (m[1], m[2]) if m else (clean(title), 'Sticker Lokam')
    files = sorted(p for p in src.rglob('*') if p.is_file() and not p.name.startswith('.') and '__MACOSX' not in p.parts)
    art = [p for p in files if p.suffix.lower() in VIDEO | STILL]; snd = {p.stem: p for p in files if p.suffix.lower() in SOUND}
    emo = next((json.loads(p.read_text('utf8')) for p in files if p.name == 'emoji.json'), {})
    cat = next((p.read_text('utf8').strip()[:20] for p in files if p.name == 'category.txt'), '')
    if not 3 <= len(art) <= 30: raise ValueError(f'{len(art)} stickers found; a pack needs 3 to 30')
    got = []
    for p in art:
        try:
            fr, ms = read(p, tmp)
            if not fr: raise ValueError('no picture in this file')
            a = snd.get(p.stem) or (p if p.suffix.lower() in VIDEO and has_audio(p) else None)
            got.append((p, fr, ms, sound(a, tmp) if a else None))
        except Exception as e: log.append(f'- ⚠️ **{name}**: skipped `{p.name}` ({e})')
    if len(got) < 3: raise ValueError('fewer than 3 stickers could be read')
    moving = any(len(g[1]) > 1 for g in got); pid = 'p' + hashlib.sha1(name.encode()).hexdigest()[:10]; new = Path(tmp) / pid; shutil.rmtree(new, ignore_errors=True); new.mkdir(); S = []
    put = lambda i, b, ext: (lambda n: ((new / n).write_bytes(b), n)[1])(f'{i:02d}-{hashlib.sha1(b).hexdigest()[:8]}.{ext}')
    for i, (p, fr, ms, a) in enumerate(got, 1):
        if moving and len(fr) == 1: fr, ms = wiggle(fr[0])
        nm = clean(re.sub(r'^\d+[\s._-]+', '', p.stem)) or str(i)
        s = {'f': put(i, webp(fr, ms, moving), 'webp'), 'n': nm, 'e': emo.get(nm, '😀')}
        if a: s.update(a=put(i, a[0], 'opus'), d=a[1], w=a[2])
        S.append(s)
    t = got[0][1][0]; t = t.crop(t.getbbox()); t = ImageOps.contain(t, (96, 96), Image.LANCZOS); c = Image.new('RGBA', (96, 96), (0, 0, 0, 0)); c.paste(t, ((96 - t.width) // 2, (96 - t.height) // 2))
    b = io.BytesIO(); c.save(b, 'PNG', optimize=True); tray = put(0, b.getvalue(), 'png')
    v = hashlib.sha1(json.dumps([S, tray, by]).encode()).hexdigest()[:8]
    old = OUT / pid / 'pack.json'; at = json.loads(old.read_text('utf8')).get('at') if old.exists() else None
    (new / 'pack.json').write_text(json.dumps({'id': pid, 'name': name, 'by': by, 'cat': cat, 'v': v, 'animated': moving, 'tray': tray, 'at': at or int(__import__('time').time() * 1000), 's': S}, ensure_ascii=False, separators=(',', ':')), 'utf8')
    shutil.rmtree(OUT / pid, ignore_errors=True); shutil.move(str(new), OUT / pid)
    log.append(f'- ✅ **{name}**: {len(S)} stickers, {sum(1 for s in S if "a" in s)} with sound')

def main():
    OUT.mkdir(exist_ok=True); UP.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        jobs, loose = [], Path(tmp) / 'loose'; loose.mkdir()
        for p in sorted(UP.iterdir()):
            if p.name.startswith('.') or p.name == 'README.md': continue
            if p.is_dir(): jobs.append((p.name, p, p))
            elif p.suffix.lower() == '.zip':
                d = Path(tempfile.mkdtemp(dir=tmp))
                try:
                    with zipfile.ZipFile(p) as z:
                        if sum(i.file_size for i in z.infolist()) > 800 << 20: raise ValueError('ZIP is too large')
                        z.extractall(d)
                    jobs.append((p.stem, d, p))
                except Exception as e: log.append(f'- ❌ **{p.name}**: {e}'); p.unlink()
            else: shutil.move(str(p), loose / p.name)
        if any(loose.iterdir()):
            msg = os.environ.get('MSG', '').split('\n')[0].strip()
            jobs.append((msg if msg and not re.match(r'(add files via upload|merge (branch|pull) )', msg, re.I) else 'New stickers ' + __import__('time').strftime('%d %b'), loose, None))
        for title, src, orig in jobs:
            try: build(title, src, tmp)
            except Exception as e: log.append(f'- ❌ **{title}**: {e}')
            if orig: shutil.rmtree(orig) if orig.is_dir() else orig.unlink(missing_ok=True)
    gone = OUT / 'remove.txt'  # pack names, one a line: these packs are deleted
    if gone.exists():
        names = {clean(x) for x in gone.read_text('utf8').splitlines() if x.strip()}
        for p in list(OUT.glob('*/pack.json')):
            if json.loads(p.read_text('utf8'))['name'] in names: shutil.rmtree(p.parent); log.append('- 🗑️ removed a pack')
        gone.write_text('', 'utf8')
    packs = [json.loads(p.read_text('utf8')) for p in OUT.glob('*/pack.json')]; packs.sort(key=lambda p: -p.get('at', 0))
    top = OUT / 'order.txt'  # optional: pack names, one a line, shown first
    if top.exists():
        o = [clean(x) for x in top.read_text('utf8').splitlines() if x.strip()]; packs.sort(key=lambda p: o.index(p['name']) if p['name'] in o else len(o))
    (OUT / 'packs.json').write_text(json.dumps({'base': 'https://siyadkm.github.io/stickers/', 'packs': packs}, ensure_ascii=False, separators=(',', ':')), 'utf8')
    text = '\n'.join(log) or 'Nothing new to build.'; print(text)
    if os.environ.get('GITHUB_STEP_SUMMARY'): open(os.environ['GITHUB_STEP_SUMMARY'], 'a').write(text + '\n')
main()
