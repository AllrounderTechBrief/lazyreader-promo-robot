"""Analyses one video and writes its texts. All local: ffprobe/ffmpeg, faster-whisper, tesseract, Ollama. Nothing external."""
import json, os, re, subprocess, base64, hashlib, time, urllib.request
from pathlib import Path
from . import hold


class Backends:
    """Real tools. Tests use a fake with the same methods."""
    def __init__(self, settings, ollama='http://127.0.0.1:11434'):
        self.tm, self.ollama = settings['textmaker'], ollama
        self._whisper = None

    def probe(self, path):
        out = subprocess.run(['ffprobe', '-v', 'error', '-print_format', 'json', '-show_streams', '-show_format', str(path)],
                             capture_output=True, text=True, timeout=120)
        if out.returncode:
            raise RuntimeError(out.stderr[:300])
        j = json.loads(out.stdout)
        v = next((s for s in j['streams'] if s.get('codec_type') == 'video'), None)
        if not v:
            raise RuntimeError('no video stream')
        rot = 0
        for sd in v.get('side_data_list', []) or []:
            rot = abs(int(sd.get('rotation', 0)))
        w, h = int(v['width']), int(v['height'])
        rot = rot or int((v.get('tags') or {}).get('rotate', 0) or 0)
        if rot in (90, 270):
            w, h = h, w
        return dict(width=w, height=h, duration=float(j['format'].get('duration') or v.get('duration') or 0),
                    has_audio=any(s.get('codec_type') == 'audio' for s in j['streams']))

    def frames(self, path, outdir, n, duration):
        outdir = Path(outdir); outdir.mkdir(parents=True, exist_ok=True)
        files = []
        times = [duration * (i + 0.5) / (n - 1) for i in range(n - 1)] + [max(duration - 0.7, 0)]   # last frame catches end cards
        for i, t in enumerate(times):
            f = outdir / f'f{i:02d}.jpg'
            subprocess.run(['ffmpeg', '-v', 'error', '-y', '-ss', f'{t:.2f}', '-i', str(path), '-frames:v', '1',
                            '-vf', 'scale=-2:720', str(f)], check=True, timeout=120)
            if f.exists():
                files.append(f)
        if not files:
            raise RuntimeError('no frames')
        return files

    def sheet(self, frames, out):
        cols = 3 if len(frames) > 3 else len(frames)
        rows = -(-len(frames) // cols)
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-pattern_type', 'glob', '-i', str(Path(frames[0]).parent / 'f*.jpg'),
                        '-vf', f'scale=-2:480,tile={cols}x{rows}', '-frames:v', '1', str(out)], check=True, timeout=120)
        return out

    def transcribe(self, path):
        from faster_whisper import WhisperModel
        if self._whisper is None:
            self._whisper = WhisperModel(self.tm['whisper_model'], device='cpu', compute_type='int8')
        import numpy as np   # decode with ffmpeg ourselves: avoids the PyAV version clash seen in faster-whisper
        raw = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(path), '-vn', '-ac', '1', '-ar', '16000', '-f', 'f32le', '-'],
                             capture_output=True, timeout=900, check=True).stdout
        segs, info = self._whisper.transcribe(np.frombuffer(raw, np.float32), vad_filter=True, beam_size=1)
        return dict(lang=info.language, text=' '.join(s.text.strip() for s in segs))

    def ocr(self, frames):
        texts = []
        for f in frames:
            r = subprocess.run(['tesseract', str(f), '-', '-l', 'eng+hin+guj'], capture_output=True, text=True, timeout=120)
            if r.returncode:
                r = subprocess.run(['tesseract', str(f), '-', '-l', 'eng'], capture_output=True, text=True, timeout=120)
                if r.returncode:
                    raise RuntimeError('tesseract: ' + r.stderr[:200])
            texts.append(r.stdout.strip())
        return dict(text='\n'.join(t for t in texts if t))

    def llm(self, prompt, image=None):
        last = None
        for model in self.tm['vision_models']:
            body = {'model': model, 'prompt': prompt, 'stream': False, 'options': {'temperature': 0.3, 'num_ctx': 4096}}
            if image:
                body['images'] = [base64.b64encode(Path(image).read_bytes()).decode()]
            try:
                req = urllib.request.Request(self.ollama + '/api/generate', json.dumps(body).encode(), {'Content-Type': 'application/json'})
                with urllib.request.urlopen(req, timeout=900) as r:
                    return json.load(r)['response'], model
            except Exception as e:
                last = e
        raise RuntimeError(f'model failed: {last}')


def analyze(path, backends, settings, workdir):
    """Returns the analysis part of the metadata. Never raises: failures go into analysis.errors."""
    meta = {'analysis': {'ok': False, 'errors': []}, 'transcript': {'lang': '', 'text': ''}, 'ocr': {'text': ''}, 'vision': {'description': '', 'model': ''}}
    a, errs = meta['analysis'], meta['analysis']['errors']
    try:
        a.update(backends.probe(path))
    except Exception as e:
        errs.append(f'ffprobe: {e}'); return meta
    frames = sheet = None
    try:
        frames = backends.frames(path, workdir, settings['textmaker']['frames'], a['duration'])
    except Exception as e:
        errs.append(f'frames: {e}')
    if a['has_audio']:
        try:
            meta['transcript'] = backends.transcribe(path)
        except Exception as e:
            errs.append(f'speech: {e}')
    if frames:
        try:
            meta['ocr'] = backends.ocr(frames)
        except Exception as e:
            errs.append(f'ocr: {e}')
        try:
            sheet = backends.sheet(frames, Path(workdir) / 'sheet.jpg')
        except Exception as e:
            errs.append(f'contact sheet: {e}')
    if sheet:
        try:
            d, m = backends.llm('Describe this contact sheet of video frames in two short sentences. Say what the app screen shows, '
                                'whether any people appear, and list any readable on-screen text.', sheet)
            meta['vision'] = {'description': d.strip(), 'model': m}
        except Exception as e:
            meta['vision']['error'] = str(e)   # not fatal: template text is used
    a['ok'] = not errs
    return meta


def _lint(text, brand):
    low = text.lower()
    return not any(b.lower() in low for b in brand['banned_in_generated'])


def _pick_template(brand, lang, sha):
    tpls = brand['templates'].get(lang) or brand['templates']['en']
    return tpls[int(hashlib.sha256((sha or '').encode()).hexdigest(), 16) % len(tpls)]


def brand_for(name, default, folder=None):
    """Another app's video gets that app's texts: config/*-brand.yml with a 'match' pattern for the file name."""
    import yaml
    for f in sorted((Path(folder) if folder else Path(__file__).resolve().parent.parent / 'config').glob('*-brand.yml')):
        b = yaml.safe_load(f.read_text(encoding='utf-8'))
        if b.get('match') and re.search(b['match'], name or '', re.I):
            return b
    return default


def make_texts(meta, brand, backends, sha, name=''):
    fixed = next((x for x in brand.get('fixed', []) if x['name'].lower() in re.sub(r'[\s_-]+', ' ', name).lower()), None)
    lang = 'en' if brand.get('match') else meta['transcript'].get('lang') or 'en'
    lang = lang if lang in ('en', 'hi', 'gu') else 'en'
    meta['lang'] = lang
    hook = title = None
    source = 'template'
    if fixed:
        hook, title, source = fixed['hook'], fixed['title'], 'fixed'
    elif not brand.get('match') and lang == 'en' and meta['analysis'].get('ok') and meta['vision'].get('description') is not None:
        prompt = ('Write a hook and title for a short social video about the app Lazy Reader.\n'
                  'Use ONLY these facts:\n- ' + '\n- '.join(brand['facts']) +
                  f"\n\nSpeech in the video: {meta['transcript']['text'][:800]}\nText on screen: {meta['ocr']['text'][:500]}\n"
                  f"Scene: {meta['vision']['description'][:400]}\n\n"
                  'Rules: English. No rankings, ratings, prices, user counts, competitor names or claims that are not in the facts. '
                  'Answer with JSON only: {"hook": "one or two short sentences, max 180 characters", "title": "max 70 characters, include a search keyword such as text to speech or read aloud"}')
        try:
            raw, model = backends.llm(prompt)
            j = json.loads(re.search(r'\{.*\}', raw, re.S).group(0))
            h, t = str(j['hook']).strip(), str(j['title']).strip()
            if 10 <= len(h) <= 200 and 8 <= len(t) <= 80 and _lint(h + ' ' + t, brand):
                hook, title, source = h, t, f'model:{model}'
        except Exception as e:
            meta['text_error'] = str(e)[:200]
    if not hook:
        tpl = _pick_template(brand, lang, sha)
        hook, title = tpl['hook'], tpl['title']
    tags = ' '.join(brand['hashtags'].get(lang, brand['hashtags']['en']))
    if (meta['analysis'].get('duration') or 0) > 180:
        tags = tags.replace('#Shorts', '').strip()
    voice = (brand.get('voice_line') or '').strip()
    body = hook + '\n\n' + brand['footer'] + '\n' + (voice + '\n' if voice else '') + '\n' + tags
    short = (hook + '\n' + brand['short_footer'] + '\n' + brand.get('short_tag', '#TextToSpeech'))[:290]
    full_title = (title + (' #Shorts' if '#Shorts' in tags and len(title) <= 80 else ''))[:90]
    meta['texts'] = {'titles': [full_title], 'captions': [body], 'short': [short],
                     'linkedin': [hook + '\n\n' + brand.get('linkedin_line', 'Free: ' + brand['site']) + '\n\n' + tags.replace('#Shorts', '').strip()]}
    meta['text_source'] = source
    return meta


def build(path, sha, name, backends, settings, brand, workdir):
    t0 = time.time()
    brand = brand_for(name, brand)
    meta = analyze(path, backends, settings, workdir)
    make_texts(meta, brand, backends, sha, name)
    if brand.get('match'):
        meta.update(app=brand['app'], ask_owner=bool(brand.get('ask_owner')))
    meta.update(sha256=sha, source_name=name, generated_at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()))
    meta['hold'] = hold.check(meta, settings)
    meta['seconds'] = round(time.time() - t0, 1)
    return meta
