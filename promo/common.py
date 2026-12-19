import json, os, hashlib, time, urllib.request, urllib.error, base64, tempfile
from pathlib import Path

ROOT = Path(os.environ.get('PROMO_ROOT') or Path(__file__).resolve().parent.parent)

def load_json(path, default=None):
    p = Path(path)
    if not p.exists():
        return default
    with open(p, encoding='utf-8') as f:
        return json.load(f)

def save_json(path, data):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), suffix='.tmp')
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, p)

def sha256_file(path, chunk=1 << 20):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()

def b64(s):
    return base64.b64encode(s.encode()).decode()


class HttpError(Exception):
    def __init__(self, status, body, url=''):
        super().__init__(f'{url} answered {status}: {body[:300]!r}')
        self.status, self.body, self.url = status, body, url


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


class Http:
    """Thin urllib wrapper. Tests replace it with a fake that has the same two methods."""
    def __init__(self, retries=3, timeout=120, sleep=time.sleep):
        self.retries, self.timeout, self.sleep = retries, timeout, sleep

    def request(self, method, url, headers=None, data=None, json_body=None, length=None, timeout=None):
        headers = dict(headers or {})
        if json_body is not None:
            data = json.dumps(json_body).encode()
            headers.setdefault('Content-Type', 'application/json')
        if length is not None:
            headers['Content-Length'] = str(length)
        last = None
        seekable = hasattr(data, 'seek')
        for attempt in range(self.retries if not seekable else 1):
            try:
                req = urllib.request.Request(url, data=data, headers=headers, method=method)
                with urllib.request.urlopen(req, timeout=timeout or self.timeout) as r:
                    return r.status, dict(r.headers), r.read()
            except urllib.error.HTTPError as e:
                body = e.read()
                if e.code in (429, 500, 502, 503, 504) and attempt + 1 < self.retries:
                    last = HttpError(e.code, body.decode('utf-8', 'replace'), url)
                    self.sleep(2 ** attempt * 2)
                    continue
                raise HttpError(e.code, body.decode('utf-8', 'replace'), url)
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                last = e
                if attempt + 1 < self.retries:
                    self.sleep(2 ** attempt * 2)
                    continue
                raise
        raise last

    def download(self, url, dest, headers=None):
        """GET with one manual redirect hop; the redirect target gets no Authorization header."""
        opener = urllib.request.build_opener(NoRedirect)
        req = urllib.request.Request(url, headers=headers or {})
        try:
            resp = opener.open(req, timeout=self.timeout)
        except urllib.error.HTTPError as e:
            if e.code in (301, 302, 303, 307, 308):
                resp = urllib.request.urlopen(urllib.request.Request(e.headers['Location']), timeout=self.timeout)
            else:
                raise HttpError(e.code, e.read().decode('utf-8', 'replace'), url)
        with resp, open(dest, 'wb') as f:
            while True:
                b = resp.read(1 << 20)
                if not b:
                    break
                f.write(b)
        return dest
