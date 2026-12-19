import json, os, mimetypes
from urllib.parse import quote
from .common import Http, HttpError

LIB_PREFIX = 'lib-'
MAX_ASSETS = 900  # GitHub allows 1000 per release


class GH:
    def __init__(self, repo, token, http=None):
        self.repo, self.token, self.http = repo, token, http or Http()

    def _h(self, extra=None):
        h = {'Authorization': f'Bearer {self.token}', 'Accept': 'application/vnd.github+json',
             'X-GitHub-Api-Version': '2022-11-28', 'User-Agent': 'lazyreader-promo-robot'}
        h.update(extra or {})
        return h

    def api(self, method, path, body=None, extra=None):
        st, _, data = self.http.request(method, 'https://api.github.com' + path, self._h(extra), json_body=body)
        return json.loads(data) if data else None

    def releases(self):
        out, page = [], 1
        while True:
            r = self.api('GET', f'/repos/{self.repo}/releases?per_page=100&page={page}')
            out += r
            if len(r) < 100:
                return out
            page += 1

    def assets(self, release_id):
        out, page = [], 1
        while True:
            r = self.api('GET', f'/repos/{self.repo}/releases/{release_id}/assets?per_page=100&page={page}')
            out += r
            if len(r) < 100:
                return out
            page += 1

    def library_assets(self):
        """All assets of all lib-* releases: {name: asset}. Stale (not 'uploaded') assets are returned flagged."""
        out = {}
        for rel in self.releases():
            if rel['tag_name'].startswith(LIB_PREFIX):
                for a in self.assets(rel['id']):
                    a['_release'] = rel['tag_name']
                    out[a['name']] = a
        return out

    def release_with_room(self):
        rels = sorted([r for r in self.releases() if r['tag_name'].startswith(LIB_PREFIX)], key=lambda r: r['tag_name'])
        for r in rels:
            if len(self.assets(r['id'])) < MAX_ASSETS:
                return r
        tag = f'{LIB_PREFIX}{len(rels) + 1:03d}'
        return self.api('POST', f'/repos/{self.repo}/releases',
                        {'tag_name': tag, 'name': f'Promo library {len(rels) + 1}', 'body': 'Uploaded by the PC uploader.', 'draft': False, 'prerelease': True})

    def upload_asset(self, release_id, path, name, label):
        size = os.path.getsize(path)
        url = (f'https://uploads.github.com/repos/{self.repo}/releases/{release_id}/assets'
               f'?name={quote(name)}&label={quote(label)}')
        ctype = mimetypes.guess_type(name)[0] or 'application/octet-stream'
        with open(path, 'rb') as f:
            _, _, data = self.http.request('POST', url, self._h({'Content-Type': ctype}), data=f, length=size, timeout=3600)
        return json.loads(data)

    def delete_asset(self, asset_id):
        self.http.request('DELETE', f'https://api.github.com/repos/{self.repo}/releases/assets/{asset_id}', self._h())

    def download_asset(self, asset_id, dest):
        return self.http.download(f'https://api.github.com/repos/{self.repo}/releases/assets/{asset_id}', dest,
                                  self._h({'Accept': 'application/octet-stream'}))

    def file_text(self, path):
        try:
            st, _, data = self.http.request('GET', f'https://api.github.com/repos/{self.repo}/contents/{quote(path)}',
                                            self._h({'Accept': 'application/vnd.github.raw+json'}))
            return data.decode('utf-8')
        except HttpError as e:
            if e.status == 404:
                return None
            raise

    def dispatch(self, event_type):
        self.api('POST', f'/repos/{self.repo}/dispatches', {'event_type': event_type})

    def create_issue(self, title, body):
        return self.api('POST', f'/repos/{self.repo}/issues', {'title': title, 'body': body})['number']

    def comment(self, number, body):
        self.api('POST', f'/repos/{self.repo}/issues/{number}/comments', {'body': body})

    def close_issue(self, number):
        self.api('PATCH', f'/repos/{self.repo}/issues/{number}', {'state': 'closed'})
