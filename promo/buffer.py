import json, time
from .common import Http, HttpError, b64

TUS_SINGLE_MAX = 90 * 1024 * 1024
TUS_CHUNK = 50 * 1024 * 1024


class Ambiguous(Exception):
    """The call may or may not have reached Buffer (timeout, 5xx). Check the queue before a retry."""


def q(s):
    return json.dumps(s, ensure_ascii=False)


class Buffer:
    def __init__(self, key, org, http=None, sleep=time.sleep):
        self.key, self.org, self.http, self.sleep = key, org, http or Http(), sleep

    def _h(self, extra=None):
        h = {'Authorization': 'Bearer ' + self.key, 'User-Agent': 'lazyreader-promo-robot'}
        h.update(extra or {})
        return h

    def gql(self, query):
        _, _, data = self.http.request('POST', 'https://api.buffer.com', self._h(), json_body={'query': query})
        r = json.loads(data)
        if r.get('errors'):
            raise RuntimeError(json.dumps(r['errors'])[:400])
        return r['data']

    def discover_org(self):
        orgs = self.gql('query{account{organizations{id}}}')['account']['organizations']
        if len(orgs) != 1:
            raise RuntimeError(f'expected 1 Buffer organization, found {len(orgs)}; put the right id in settings.json')
        return orgs[0]['id']

    def channels(self):
        return self.gql('query{channels(input:{organizationId:%s}){id name service isQueuePaused}}' % q(self.org))['channels']

    def queued(self, cid):
        d = self.gql('query{posts(input:{organizationId:%s,sort:[{field:dueAt,direction:asc}],filter:{status:[scheduled],channelIds:[%s]}}){edges{node{id dueAt}}}}' % (q(self.org), q(cid)))
        return [e['node']['dueAt'] for e in d['posts']['edges'] if e['node'].get('dueAt')]

    # ---- uploads ----
    def upload_url(self, url):
        _, _, data = self.http.request('POST', 'https://uploads.buffer.com/uploads/url', self._h({'Prefer': 'wait=30'}),
                                       json_body={'url': url, 'metadata': {'name': url.split('/')[-1], 'organizationId': self.org}}, timeout=90)
        a = json.loads(data)
        return self._ready(a)

    def _ready(self, a):
        for _ in range(12):
            if a.get('status') in (None, 'ready', 'READY'):
                return a['id']
            self.sleep(10)
            try:
                d = self.gql('query{assets(input:{organizationId:%s,ids:[%s]}){edges{node{id status type}}}}' % (q(self.org), q(a['id'])))
                node = d['assets']['edges'][0]['node']
                a = {'id': a['id'], 'status': node['status']}
            except Exception:
                pass
        raise RuntimeError(f"asset {a.get('id')} not ready after waiting")

    def upload_file(self, path, name):
        import os
        size = os.path.getsize(path)
        meta = 'filename %s,organizationId %s' % (b64(name), b64(self.org))
        base = {'Tus-Resumable': '1.0.0', 'Upload-Metadata': meta}
        if size <= TUS_SINGLE_MAX:
            with open(path, 'rb') as f:
                _, _, data = self.http.request('POST', 'https://uploads.buffer.com/uploads',
                                               self._h({**base, 'Content-Type': 'application/offset+octet-stream', 'Upload-Length': str(size)}),
                                               data=f, length=size, timeout=900)
            return self._ready(json.loads(data))
        # large file: create, then send parts (resumes from the server's offset after a failure)
        st, hdr, data = self.http.request('POST', 'https://uploads.buffer.com/uploads', self._h({**base, 'Upload-Length': str(size)}))
        loc = {k.lower(): v for k, v in hdr.items()}.get('location')
        if not loc:
            raise RuntimeError('Buffer gave no upload location')
        if loc.startswith('/'):
            loc = 'https://uploads.buffer.com' + loc
        offset, last, fails = 0, data, 0
        with open(path, 'rb') as f:
            while offset < size:
                f.seek(offset)
                chunk = f.read(TUS_CHUNK)
                try:
                    _, hdr, last = self.http.request('PATCH', loc, self._h({'Tus-Resumable': '1.0.0', 'Content-Type': 'application/offset+octet-stream', 'Upload-Offset': str(offset)}),
                                                     data=chunk, timeout=900)
                    offset += len(chunk); fails = 0
                except Exception:
                    fails += 1
                    if fails > 3:
                        raise
                    self.sleep(5)
                    _, hdr, _ = self.http.request('HEAD', loc, self._h({'Tus-Resumable': '1.0.0'}))
                    offset = int({k.lower(): v for k, v in hdr.items()}['upload-offset'])
        try:
            return self._ready(json.loads(last))
        except (ValueError, TypeError):
            return loc.rstrip('/').split('/')[-1]

    # ---- posts ----
    def create_post(self, cid, text, due_utc, asset_gql, meta_gql):
        qry = ('mutation{createPost(input:{channelId:%s,text:%s,schedulingType:automatic,mode:customScheduled,dueAt:%s,assets:[%s] %s})'
               '{... on PostActionSuccess{post{id}} ... on MutationError{message}}}') % (q(cid), q(text), q(due_utc), asset_gql, meta_gql)
        try:
            r = self.gql(qry)['createPost']
        except HttpError as e:
            if e.status >= 500 or e.status == 429:
                raise Ambiguous(str(e))
            raise
        except (TimeoutError, ConnectionError, OSError) as e:
            raise Ambiguous(str(e))
        if r.get('message') or not r.get('post'):
            raise RuntimeError(r.get('message') or 'no answer from Buffer')
        return r['post']['id']
