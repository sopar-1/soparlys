#!/usr/bin/env python3
# Melodia: static file server + MP4 (cover + lirik) renderer untuk Termux
import hashlib, io, json, os, re, shutil, subprocess, tempfile, urllib.parse, urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.environ.get("MELODIA_PORT", "8080"))
FONT = "/system/fonts/Roboto-Regular.ttf"
RENDER_VER = "4"
CACHE = os.path.join(tempfile.gettempdir(), "melodia_cache")
os.makedirs(CACHE, exist_ok=True)

W, H = 720, 1280
ACCENT = (30, 215, 96)
TEXT = (244, 246, 251)
MUTED = (178, 184, 200)
F_TITLE = ImageFont.truetype(FONT, 38)
F_ARTIST = ImageFont.truetype(FONT, 25)
F_LY = ImageFont.truetype(FONT, 28)
F_LY_ON = ImageFont.truetype(FONT, 33)
F_TAG = ImageFont.truetype(FONT, 19)
UA = "Melodia/1.0 (+termux)"

# ---------------- util ----------------
def get_url(url, timeout=60):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=timeout)

def wrap(text, font, maxw, maxlines=None):
    words = (text or "").split()
    if not words:
        return [""]
    out, cur = [], ""
    for w in words:
        t = (cur + " " + w).strip()
        if font.getlength(t) <= maxw or not cur:
            cur = t
        else:
            out.append(cur); cur = w
    if cur: out.append(cur)
    if maxlines and len(out) > maxlines:
        out = out[:maxlines]
        last = out[-1]
        while len(last) > 1 and font.getlength(last + "…") > maxw:
            last = last[:-1]
        out[-1] = last + "…"
    return out

def cover_fill(im, w, h):
    im = im.convert("RGB")
    r = max(w / im.width, h / im.height)
    im = im.resize((max(1, int(im.width * r + .5)), max(1, int(im.height * r + .5))), Image.LANCZOS)
    x = (im.width - w) // 2; y = (im.height - h) // 2
    return im.crop((x, y, x + w, y + h))

def probe_duration(path):
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                            "-of", "default=nw=1:nk=1", path], capture_output=True, text=True, timeout=60)
        return float((r.stdout or "0").strip() or 0)
    except Exception:
        return 0.0

# ---------------- lirik ----------------
def parse_lrc(text):
    out = []
    for line in text.splitlines():
        stamps = re.findall(r"\[(\d+):(\d+(?:\.\d+)?)\]", line)
        if not stamps: continue
        txt = re.sub(r"\[[^\]]*\]", "", line).strip()
        for m, s in stamps:
            out.append((int(m) * 60 + float(s), txt))
    out.sort(key=lambda x: x[0])
    return out

def fetch_lyrics(title, artist, dur):
    try:
        q = urllib.parse.urlencode({"track_name": title, "artist_name": artist})
        with get_url("https://lrclib.net/api/search?" + q, timeout=20) as r:
            items = json.load(r)
    except Exception:
        return None, None
    if not isinstance(items, list) or not items:
        return None, None
    best, bs = None, -1e9
    for it in items:
        if not isinstance(it, dict): continue
        s = (10 if it.get("syncedLyrics") else 0) + (2 if it.get("plainLyrics") else 0)
        d = it.get("duration") or 0
        if dur and d: s -= min(8, abs(float(d) - dur))
        if s > bs: bs, best = s, it
    if not best: return None, None
    if best.get("syncedLyrics"):
        lines = parse_lrc(best["syncedLyrics"])
        if lines: return "sync", lines
    if best.get("plainLyrics"):
        pl = [l.strip() for l in best["plainLyrics"].splitlines() if l.strip()]
        if pl: return "plain", pl
    return None, None

# ---------------- gambar ----------------
def make_bg(cover):
    if cover is not None:
        base = cover_fill(cover, W, H).filter(ImageFilter.GaussianBlur(26))
        base = Image.eval(base, lambda v: int(v * 0.55)).convert("RGBA")
    else:
        base = Image.new("RGBA", (W, H), (12, 14, 22, 255))
    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    for y in range(H):
        d.line([(0, y), (W, y)], fill=(4, 5, 10, int(216 * (y / H) ** 1.55)))
    base = Image.alpha_composite(base, ov)
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse([-220, -300, W + 220, 420], fill=(30, 215, 96, 30))
    glow = glow.filter(ImageFilter.GaussianBlur(90))
    return Image.alpha_composite(base, glow)

def window_lines(texts, a, n=5):
    if a < 0:
        win = texts[:n]
        return win, -1
    half = n // 2
    start = max(0, a - half)
    if start + n > len(texts):
        start = max(0, len(texts) - n)
    return texts[start:start + n], a - start

_RENDER_BASE = None

def render_base(bg, cover, title, artist):
    img = bg.copy()
    d = ImageDraw.Draw(img)
    cs = 320
    x = (W - cs) // 2
    top = 128
    tw = F_TAG.getlength("MELODIA")
    d.text(((W - tw) / 2, top - 44), "MELODIA", font=F_TAG, fill=(255, 255, 255, 118))
    if cover is not None:
        sh = Image.new("RGBA", (cs + 90, cs + 90), (0, 0, 0, 0))
        ImageDraw.Draw(sh).rounded_rectangle([45, 45, 45 + cs, 45 + cs], radius=30, fill=(0, 0, 0, 175))
        img.alpha_composite(sh.filter(ImageFilter.GaussianBlur(22)), (x - 45, top - 45 + 18))
        c = cover_fill(cover, cs, cs)
        mask = Image.new("L", (cs, cs), 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, cs - 1, cs - 1], radius=30, fill=255)
        img.paste(c, (x, top), mask)
    else:
        d.rounded_rectangle([x, top, x + cs, top + cs], radius=30, fill=(255, 255, 255, 20))
    ty = top + cs + 40
    for line in wrap(title, F_TITLE, W - 110, 2):
        d.text(((W - F_TITLE.getlength(line)) / 2, ty), line, font=F_TITLE, fill=TEXT + (255,))
        ty += 46
    if artist:
        for line in wrap(artist, F_ARTIST, W - 140, 1):
            d.text(((W - F_ARTIST.getlength(line)) / 2, ty + 2), line, font=F_ARTIST, fill=MUTED + (225,))
        ty += 36
    # garis pemisah
    d.line([(W / 2 - 34, ty + 18), (W / 2 + 34, ty + 18)], fill=(255, 255, 255, 90), width=2)
    return img.convert("RGB")

def render_frame(base, win, act):
    img = base.copy()
    d = ImageDraw.Draw(img)
    cy = 902
    gap = 86
    n = len(win)
    y0 = cy - (n - 1) * gap / 2
    for i, line in enumerate(win):
        on = (i == act)
        f = F_LY_ON if on else F_LY
        if on:
            col = ACCENT + (255,)
        else:
            col = (206, 212, 226, 205) if line else (255, 255, 255, 60)
        txt = line or "\u266a"
        parts = wrap(txt, f, W - 100, 2)
        yy = y0 + i * gap - (len(parts) - 1) * 21
        for j, ptxt in enumerate(parts):
            px = (W - f.getlength(ptxt)) / 2
            py = yy + j * 40
            if on:
                d.text((px, py), ptxt, font=f, fill=col, stroke_width=1, stroke_fill=col)
            else:
                d.text((px, py), ptxt, font=f, fill=col)
    return img

def _render_one(task):
    i, win, act, path = task
    im = render_frame(_RENDER_BASE, win, act)
    im.save(path, "PNG", optimize=False)
    return i, path

def make_plan(kind, lines, dur):
    plan = []
    if kind == "sync" and lines:
        times = [t for t, _ in lines]
        texts = [x for _, x in lines]
        if dur and times and (max(times) > dur * 1.02 or len(times) * 0.9 > dur):
            # Lirik tidak sepadan dengan durasi audio (versi beda / audio dipotong).
            # Sebar merata supaya lirik tetap berjalan, bukan diam di satu baris.
            n = max(1, len(texts))
            step = (dur * 0.94) / n
            times = [0.4 + i * step for i in range(n)]
            cap = max(0.0, dur - 0.2)
            times = [min(t, cap) for t in times]
        if times and times[0] > 0.3:
            win, act = window_lines(texts, -1)
            plan.append([0.0, times[0], win, act])
        for i, t in enumerate(times):
            end = times[i + 1] if i + 1 < len(times) else (dur if dur and dur > t else t + 6)
            if end - t < 0.35: end = t + 0.35
            win, act = window_lines(texts, i)
            plan.append([t, end, win, act])
    elif kind == "plain" and lines:
        pages = [lines[i:i + 6] for i in range(0, len(lines), 6)] or [[""]]
        per = max(4.5, (dur or len(pages) * 5) / len(pages))
        t = 0.0
        for pg in pages:
            plan.append([t, t + per, pg, -1])
            t += per
    else:
        plan.append([0.0, dur or 10.0, ["Lirik tidak tersedia untuk lagu ini"], -1])
    # merge segmen identik
    merged = []
    for s in plan:
        if merged and merged[-1][2] == s[2] and merged[-1][3] == s[3] and abs(merged[-1][1] - s[0]) < 0.02:
            merged[-1][1] = s[1]
        else:
            merged.append(s)
    if dur:
        merged[-1][1] = max(merged[-1][1], dur)
        for m in merged:
            m[0] = min(m[0], dur); m[1] = min(m[1], dur)
        merged = [m for m in merged if m[1] - m[0] > 0.05]
    return merged

def build_video(outpath, title, artist, audio_url, img_url):
    ws = tempfile.mkdtemp(prefix="mel_")
    try:
        ap = os.path.join(ws, "audio.bin")
        with get_url(audio_url, timeout=150) as r, open(ap, "wb") as f:
            shutil.copyfileobj(r, f, 1 << 16)
        if os.path.getsize(ap) < 5000:
            raise RuntimeError("audio gagal diunduh")
        dur = probe_duration(ap)
        cover = None
        if img_url:
            try:
                with get_url(img_url, timeout=45) as r:
                    cover = Image.open(io.BytesIO(r.read())).convert("RGB")
            except Exception:
                cover = None
        kind, lines = fetch_lyrics(title, artist, dur)
        bg = make_bg(cover)
        plan = make_plan(kind, lines, dur)
        global _RENDER_BASE
        _RENDER_BASE = render_base(bg, cover, title, artist)
        tasks, durs = [], {}
        for idx, (st, en, win, act) in enumerate(plan):
            p = os.path.join(ws, "f%03d.png" % idx)
            durs[idx] = en - st
            tasks.append((idx, win, act, p))
        made = {}
        try:
            import multiprocessing as _mp
            ctx = _mp.get_context("fork")
            with ctx.Pool(processes=min(4, os.cpu_count() or 1)) as pool:
                for i, pth in pool.imap_unordered(_render_one, tasks, chunksize=1):
                    made[i] = pth
        except Exception:
            made = {}
        for t in tasks:
            if t[0] not in made:
                made[t[0]] = _render_one(t)[1]
        files = [(made[i], durs[i]) for i in sorted(made)]
        if not files:
            raise RuntimeError("tidak ada frame")
        lst = os.path.join(ws, "list.txt")
        with open(lst, "w", encoding="utf-8") as f:
            for p, dd in files:
                f.write("file '%s'\nduration %.3f\n" % (p.replace("'", "'\\''"), max(0.04, dd)))
            f.write("file '%s'\n" % files[-1][0].replace("'", "'\\''"))
        cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
               "-f", "concat", "-safe", "0", "-i", lst, "-i", ap,
               "-map", "0:v", "-map", "1:a",
               "-fps_mode", "vfr",
               "-c:v", "libx264", "-preset", "ultrafast", "-crf", "26",
               "-tune", "stillimage", "-pix_fmt", "yuv420p",
               "-c:a", "aac", "-b:a", "128k", "-ac", "2", "-ar", "44100",
               "-shortest", "-movflags", "+faststart", outpath]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=2400)
        if r.returncode != 0 or not os.path.exists(outpath) or os.path.getsize(outpath) < 10000:
            raise RuntimeError("ffmpeg gagal: " + ((r.stderr or "")[-350:] or "unknown"))
    finally:
        shutil.rmtree(ws, ignore_errors=True)

# ---------------- HTTP ----------------
class Handler(SimpleHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def __init__(self, *a, **k):
        super().__init__(*a, directory=ROOT, **k)
    def log_message(self, fmt, *args):
        first = args[0] if args else ""
        if "/api/" in str(first):
            return
        super().log_message(fmt, *args)
    def send_json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)
    def end_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        super().end_headers()
    def _path(self):
        return urllib.parse.urlparse(self.path).path
    def do_GET(self):
        if self._path() == "/api/health":
            return self.send_json(200, {"ok": True})
        return super().do_GET()
    def do_POST(self):
        if self._path() != "/api/mp4":
            return self.send_json(404, {"error": "not found"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if n > 0 else b"{}"
            req = json.loads(raw.decode("utf-8") or "{}")
            if not isinstance(req, dict): req = {}
            title = (req.get("title") or "Lagu").strip()[:200]
            artist = (req.get("artist") or "").strip()[:200]
            audio = (req.get("audio") or "").strip()
            img = (req.get("img") or "").strip()
            if not audio:
                return self.send_json(400, {"error": "URL audio kosong"})
            key = hashlib.md5((title + "|" + artist + "|" + audio + "|" + img + "|rv" + RENDER_VER).encode()).hexdigest()
            out = os.path.join(CACHE, key + ".mp4")
            if not (os.path.exists(out) and os.path.getsize(out) > 10000):
                build_video(out, title, artist, audio, img)
            size = os.path.getsize(out)
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(size))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Disposition", 'attachment; filename="video.mp4"')
            self.end_headers()
            with open(out, "rb") as f:
                shutil.copyfileobj(f, self.wfile, 1 << 16)
        except Exception as e:
            try:
                self.send_json(500, {"error": str(e)[:400] or "gagal"})
            except Exception:
                pass

if __name__ == "__main__":
    print("Melodia server di http://127.0.0.1:%d" % PORT, flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
