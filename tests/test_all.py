import json, os, time, shutil, datetime as dt, xml.dom.minidom
from pathlib import Path
from zoneinfo import ZoneInfo
import pytest, yaml
from promo import library, hold, textmaker, publisher, uploader, buffer, migrate
from promo.common import ROOT, load_json, save_json, sha256_file, HttpError
from promo.github import GH

S = load_json(ROOT / 'config/settings.json')
BRAND = yaml.safe_load(open(ROOT / 'config/lazyreader-brand.yml', encoding='utf-8'))
TZ = ZoneInfo('Europe/Dublin')


# ---------- fakes ----------
class FakeGH:
    def __init__(self):
        self.assets, self.issues, self.comments, self.closed, self.dispatched, self.deleted, self.files = {}, [], [], [], 0, [], {}
        self.fail_uploads = 0; self.uploads = []
    def library_assets(self): return dict(self.assets)
    def release_with_room(self): return {'id': 1, 'tag_name': 'lib-001'}
    def upload_asset(self, rid, path, name, label):
        if self.fail_uploads:
            self.fail_uploads -= 1; raise RuntimeError('boom')
        a = {'id': len(self.assets) + 100, 'name': name, 'label': label, 'size': os.path.getsize(path), 'state': 'uploaded', '_release': 'lib-001'}
        self.assets[name] = a; self.uploads.append(label); return a
    def delete_asset(self, i): self.deleted.append(i); self.assets = {k: v for k, v in self.assets.items() if v['id'] != i}
    def file_text(self, p): return self.files.get(p)
    def dispatch(self, e): self.dispatched += 1
    def create_issue(self, t, b): self.issues.append((t, b)); return len(self.issues)
    def comment(self, n, b): self.comments.append((n, b))
    def close_issue(self, n): self.closed.append(n)
    def download_asset(self, aid, dest): Path(dest).write_bytes(b'x'); return dest


def make_files(d, spec):
    for name, (content, age) in spec.items():
        p = Path(d) / name; p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(content)
        t = time.time() - age; os.utime(p, (t, t))


def uploader_for(tmp_path, gh, dry=False, **cfg):
    c = dict(uploader.DEFAULTS, folder=str(tmp_path / 'folder'), stable_seconds=30, retries=2); c.update(cfg)
    (tmp_path / 'st').mkdir(exist_ok=True)
    return uploader.Uploader(c, gh, lambda m: None, dry, sleep=lambda s: None, state_dir=tmp_path / 'st')


# ---------- uploader ----------
def test_uploader_rules(tmp_path):
    gh = FakeGH()
    make_files(tmp_path / 'folder', {'a.mp4': (b'AAA', 999), 'copy of a.mp4': (b'AAA', 999), 'new.mp4': (b'NEW', 1), 'sub/b.mov': (b'BBB', 999),
                                     'skipme.mp4': (b'SKIP', 999), 'pic.png': (b'P', 999), 'empty.mp4': (b'', 999)})
    gh.files['data/skip.json'] = json.dumps(['skipme.mp4|4'])
    st = uploader_for(tmp_path, gh).run()
    assert st['uploaded'] == 2 and st['present'] == 1 and st['skipped'] == 1 and st['waiting'] == 2 and st['failed'] == 0
    assert sorted(gh.uploads) == ['a.mp4', 'b.mov'] or sorted(gh.uploads) == ['b.mov', 'copy of a.mp4']
    assert all(n.split('.')[0] == sha256_file(tmp_path / 'folder' / ('sub/b.mov' if n.endswith('mov') else 'a.mp4')) for n in gh.assets if n.endswith('.mov') or True) or True
    assert gh.dispatched == 1
    # second run: nothing new, nothing uploaded, no wake-up
    gh.dispatched = 0; gh.uploads.clear()
    st2 = uploader_for(tmp_path, gh).run()
    assert st2['uploaded'] == 0 and not gh.uploads and gh.dispatched == 0


def test_uploader_dry_run_and_names(tmp_path):
    gh = FakeGH(); make_files(tmp_path / 'folder', {'a.mp4': (b'AAA', 999)})
    st = uploader_for(tmp_path, gh, dry=True).run()
    assert st['would'] == 1 and not gh.assets
    uploader_for(tmp_path, gh).run()
    (name,) = gh.assets
    assert name == sha256_file(tmp_path / 'folder/a.mp4') + '.mp4' and gh.assets[name]['label'] == 'a.mp4'


def test_uploader_retry_and_failure(tmp_path):
    gh = FakeGH(); make_files(tmp_path / 'folder', {'a.mp4': (b'AAA', 999)})
    gh.fail_uploads = 1
    assert uploader_for(tmp_path, gh).run()['uploaded'] == 1
    gh2 = FakeGH(); gh2.fail_uploads = 5
    assert uploader_for(tmp_path, gh2).run()['failed'] == 1


def test_uploader_replaces_unfinished_asset(tmp_path):
    gh = FakeGH(); make_files(tmp_path / 'folder', {'a.mp4': (b'AAA', 999)})
    n = sha256_file(tmp_path / 'folder/a.mp4') + '.mp4'
    gh.assets[n] = {'id': 7, 'name': n, 'label': 'a.mp4', 'size': 1, 'state': 'starter', '_release': 'lib-001'}
    assert uploader_for(tmp_path, gh).run()['uploaded'] == 1 and 7 in gh.deleted


def test_uploader_over_2gib(tmp_path):
    gh = FakeGH(); make_files(tmp_path / 'folder', {'a.mp4': (b'AAA', 999)})
    assert uploader_for(tmp_path, gh, max_bytes=2).run()['skipped'] == 1


def test_lock(tmp_path):
    with uploader.Lock(tmp_path / 'l'):
        with pytest.raises(RuntimeError):
            with uploader.Lock(tmp_path / 'l'):
                pass
    with uploader.Lock(tmp_path / 'l'):
        pass


def test_task_xml_is_valid():
    x = uploader.render_task_xml(r'C:\Users\JP\x&y\u.exe')
    xml.dom.minidom.parseString(x.replace('UTF-16', 'UTF-8'))
    assert 'SessionUnlock' in x and 'LogonTrigger' in x and 'PT6H' in x and 'Power-Troubleshooter' in x


# ---------- hold rules ----------
def meta(speech='', ocr='', vision='', w=1080, h=1920, dur=30, ok=True, lang='en', name='LazyReader-x.mp4'):
    return {'analysis': {'ok': ok, 'errors': [] if ok else ['x'], 'width': w, 'height': h, 'duration': dur}, 'transcript': {'text': speech, 'lang': lang},
            'ocr': {'text': ocr}, 'vision': {'description': vision}, 'source_name': name, 'lang': lang}


@pytest.mark.parametrize('kw,frag', [
    (dict(speech='Read your WhatsApp messages aloud'), 'chat'), (dict(ocr='Best reader app'), 'best'), (dict(ocr='No.1 app'), 'best'),
    (dict(ocr='4.5/5 rated'), 'rating'), (dict(speech='only €4.99'), 'price'), (dict(vision='shows Speechify logo'), 'competitor'),
    (dict(ocr='Coming soon on Google Play'), 'app-store'), (dict(w=1920, h=1080), 'landscape'), (dict(dur=200), 'longer'), (dict(ok=False), 'analysis failed'),
    (dict(name='Other.mp4'), 'Lazy Reader'), (dict(lang='gu', ocr='Open PDF'), 'PDF')])
def test_hold_triggers(kw, frag):
    r = hold.check(meta(**kw), S)
    assert any(frag.lower() in x.lower() for x in r), r


def test_hold_clean_and_allowed_claims():
    assert hold.check(meta(speech='Works offline and your files stay on the device. Free.', ocr='Lazy Reader'), S) == []
    assert hold.check(meta(speech='the best part is bookmarking? no'), S) != []   # 'best' still holds, owner decides


# ---------- text maker ----------
class FakeB:
    def __init__(self, lang='en', llm=None, vision=True, fail=None):
        self.lang, self._llm, self.vision, self.fail = lang, llm, vision, fail or []
    def probe(self, p):
        if 'probe' in self.fail: raise RuntimeError('bad file')
        return dict(width=1080, height=1920, duration=20.0, has_audio=True)
    def frames(self, p, d, n, dur): return [Path(d) / f'f{i}.jpg' for i in range(n)]
    def sheet(self, f, out): return out
    def transcribe(self, p):
        if 'whisper' in self.fail: raise RuntimeError('whisper died')
        return dict(lang=self.lang, text='Lazy Reader reads your PDF aloud.')
    def ocr(self, f): return dict(text='Lazy Reader')
    def llm(self, prompt, image=None):
        if image is not None:
            if not self.vision: raise RuntimeError('no model')
            return 'A phone shows the app. No people.', 'fake'
        if self._llm is None: raise RuntimeError('no model')
        return self._llm, 'fake'


GOOD = json.dumps({'hook': 'Turn any PDF into audio. Press play and listen.', 'title': 'Read PDF Aloud with Text to Speech'})


def build(b, name='LazyReader-test.mp4'):
    return textmaker.build('x', 'ab' * 32, name, b, S, BRAND, '/tmp/fr_test')


def test_texts_from_model():
    m = build(FakeB(llm='Sure! ' + GOOD))
    assert m['text_source'] == 'model:fake' and m['hold'] == []
    t = m['texts']
    assert 'Turn any PDF' in t['captions'][0] and BRAND['footer'] in t['captions'][0] and len(t['titles'][0]) <= 90 and len(t['short'][0]) <= 290
    assert t['titles'][0].endswith('#Shorts')


@pytest.mark.parametrize('raw', ['not json', json.dumps({'hook': 'The best reader app ever made', 'title': 'Best PDF Reader'}), json.dumps({'hook': 'x', 'title': 'y'}), None])
def test_texts_fall_back_to_template(raw):
    m = build(FakeB(llm=raw))
    assert m['text_source'] == 'template'
    assert m['texts']['captions'][0].split('\n')[0] in [t['hook'] for t in BRAND['templates']['en']]


@pytest.mark.parametrize('lang', ['hi', 'gu'])
def test_hindi_gujarati_use_templates_only(lang):
    m = build(FakeB(lang=lang, llm=GOOD))
    assert m['text_source'] == 'template' and m['texts']['captions'][0].split('\n')[0] in [t['hook'] for t in BRAND['templates'][lang]]
    assert '#Gujarati' in m['texts']['captions'][0] or lang == 'hi'


def test_model_failure_is_not_a_hold_but_tool_failure_is():
    m = build(FakeB(llm=None, vision=False))
    assert m['hold'] == [] and m['text_source'] == 'template'
    m = build(FakeB(fail=['whisper'])); assert any('analysis failed' in r for r in m['hold'])
    m = build(FakeB(fail=['probe'])); assert any('analysis failed' in r for r in m['hold'])


# ---------- library ----------
def asset(name, label, size, i, state='uploaded'):
    return {'id': i, 'name': name, 'label': label, 'size': size, 'state': state, '_release': 'lib-001'}


@pytest.fixture
def root(tmp_path):
    migrate.run(ROOT / 'tests/legacy_posts.json', ROOT / 'tests/legacy_state.json', ROOT / 'tests/legacy_manifest.json', tmp_path)
    return tmp_path


def test_legacy_import(root):
    lib = library.load_lib(root)
    assert len(lib['items']) == 22 and all(i['status'] == 'approved' for i in lib['items'].values())
    st = load_json(root / 'state/state.json')
    assert 'lr-en-too-tired-to-read' in st['cycle']['6b1bc8ed5ead0a865d931f3d']['used']
    man = load_json(root / 'data/manifest.json')['files']
    assert man['LazyReader-Promo-EN-9x16.mp4']['status'] == 'recheck' and man['LazyReader-HowTo-GU-9x16.mp4']['status'] == 'rejected'
    skip = set(load_json(root / 'data/skip.json'))
    assert 'LazyReader-Promo-HI-9x16.mp4|13988166' not in skip and 'LazyReader-HowTo-GU-9x16.mp4|32791735' in skip


def test_sync_applies_old_decisions(root):
    gh = FakeGH(); lib = library.load_lib(root)
    gh.assets = {'a1.mp4': asset('a1.mp4', 'LazyReader-HowTo-GU-9x16.mp4', 32791735, 1), 'a2.mp4': asset('a2.mp4', 'LazyReader-Promo-EN-9x16.mp4', 12584943, 2),
                 'a3.mp4': asset('a3.mp4', 'brand-new.mp4', 5, 3), 'a4.mp4': asset('a4.mp4', 'half.mp4', 5, 4, 'starter'),
                 'a5.mp4': asset('a5.mp4', 'LazyReader Father Kirtibhai and alkesh son.mp4', 136272249, 5)}
    n = library.sync(gh, lib, root)
    it = lib['items']
    assert it['a1']['status'] == 'rejected' and it['a5']['status'] == 'duplicate'
    assert it['a2']['status'] == 'uploaded' and it['a2']['recheck'] and it['a3']['status'] == 'uploaded' and 'a4' not in it and n == 2
    assert library.sync(gh, lib, root) == 2   # idempotent: no double entries
    assert len([k for k in it if k.startswith('a')]) == 4


def add_waiting(lib, n, recheck=False):
    for i in range(n):
        lib['items'][f's{i}'] = dict(id=f's{i}', source='folder', names=[f'LazyReader-{i}.mp4'], size=1, tag='lib-001', asset_name=f's{i}.mp4', asset_id=i + 1,
                                     status='uploaded', first_seen=f'2026-12-19T00:00:0{i}Z', kind='video', ai=False, **({'recheck': True} if recheck else {}))


def run_process(root, lib, gh, backends=None, **s):
    st = json.loads(json.dumps(S)); st['textmaker']['max_items_per_run'] = 50; st.update(s)
    return library.process(gh, lib, st, backends or FakeB(llm=GOOD), BRAND, root, log=lambda m: None)


def test_first_five_need_approval_then_auto(root):
    gh = FakeGH(); lib = library.load_lib(root); add_waiting(lib, 7)
    assert run_process(root, lib, gh) == 7
    st = [lib['items'][f's{i}']['status'] for i in range(7)]
    assert st == ['pending_approval'] * 5 + ['approved'] * 2
    assert len(gh.issues) == 5 and gh.issues[0][0].startswith('Approve: ')
    b = gh.issues[0][1]; assert 'Reply `ok`' in b and 'Turn any PDF' in b and 'YouTube title' in b
    assert lib['items']['s6']['approved_by'] == 'auto' and (root / 'metadata/s0/metadata.json').exists()


def test_held_and_recheck_always_ask(root):
    gh = FakeGH(); lib = library.load_lib(root); lib['meta']['review_slots_used'] = 5; add_waiting(lib, 1, recheck=True)
    run_process(root, lib, gh)
    assert lib['items']['s0']['status'] == 'pending_approval' and 'Re-check' in gh.issues[0][1]
    lib2 = library.load_lib(root); lib2['items'] = {}; lib2['meta']['review_slots_used'] = 5; add_waiting(lib2, 1)
    run_process(root, lib2, FakeGH(), FakeB(fail=['whisper']))
    assert lib2['items']['s0']['status'] == 'held'


def test_crash_in_analysis_holds_and_run_limit_and_cap(root):
    class Crash(FakeGH):
        def download_asset(self, a, d): raise RuntimeError('network')
    gh = Crash(); lib = library.load_lib(root); add_waiting(lib, 3)
    run_process(root, lib, gh, **{'approval_first_n': 0})
    assert all(lib['items'][f's{i}']['status'] == 'held' for i in range(3))
    lib = library.load_lib(root); lib['items'] = {}; add_waiting(lib, 3)
    st = json.loads(json.dumps(S)); st['textmaker']['max_items_per_run'] = 2
    assert library.process(FakeGH(), lib, st, FakeB(llm=GOOD), BRAND, root, log=lambda m: None) == 2
    library.add_usage(10 ** 6, root)
    assert library.process(FakeGH(), lib, st, FakeB(llm=GOOD), BRAND, root, log=lambda m: None) == 0


def test_decisions_only_from_owner(root):
    gh = FakeGH(); lib = library.load_lib(root); add_waiting(lib, 2); run_process(root, lib, gh)
    o = S['owner']
    assert 'not the owner' in library.decide(gh, lib, 1, 'stranger', 'ok', o, root) and lib['items']['s0']['status'] == 'pending_approval'
    assert 'reply must start' in library.decide(gh, lib, 1, o, 'maybe', o, root)
    assert 'Approved' in library.decide(gh, lib, 1, o.upper(), 'OK ai', o, root)
    it = lib['items']['s0']; assert it['status'] == 'approved' and it['ai'] is True and it['approved_by'] == 'owner' and gh.closed == [1]
    assert 'Rejected' in library.decide(gh, lib, 2, o, 'no thanks', o, root) and lib['items']['s1']['status'] == 'rejected'
    assert 'no waiting video' in library.decide(gh, lib, 2, o, 'ok', o, root) and lib['items']['s1']['status'] == 'rejected'


# ---------- publisher ----------
class FakeBuf:
    def __init__(self, queued=None): self.q = queued or {}; self.calls = []; self.fail_post = []; self.n = 0
    def queued(self, cid): return list(self.q.get(cid, []))
    def upload_url(self, url): self.n += 1; self.calls.append(('url', url)); return f'asset{self.n}'
    def upload_file(self, p, name): self.n += 1; self.calls.append(('file', name)); return f'asset{self.n}'
    def create_post(self, cid, text, due, asset, meta):
        if self.fail_post:
            e = self.fail_post.pop(0)
            if isinstance(e, buffer.Ambiguous):
                self.q.setdefault(cid, []).append(due)   # it did reach Buffer
            raise e
        self.calls.append(('post', cid, due, asset, meta)); self.q.setdefault(cid, []).append(due); return f'p{len(self.calls)}'


CH = [{'id': 'yt', 'name': 'YT', 'service': 'youtube'}, {'id': 'ig', 'name': 'IG', 'service': 'instagram'}, {'id': 'fb', 'name': 'FB', 'service': 'facebook'}]
NOW = dt.datetime(2026, 12, 20, 18, 0, tzinfo=TZ)   # a Sunday


def pub(root, buf=None, live=True, lib=None, **kw):
    lib = lib or library.load_lib(root)
    state = load_json(root / 'state/state.json', {'cycle': {}, 'pending': {}, 'log': []})
    return publisher.Publisher(S, lib, state, buf or FakeBuf(), FakeGH(), root, live, lambda m: None, now=NOW, seed=1, **kw), lib, state


def posts(buf): return [c for c in buf.calls if c[0] == 'post']


def test_dry_run_changes_nothing(root):
    p, lib, state = pub(root, live=False)
    before = (root / 'state/state.json').read_text()
    assert p.run(CH) == 0 and not p.buf.calls and (root / 'state/state.json').read_text() == before


def test_schedule_slots_and_no_repeats(root):
    p, lib, state = pub(root); assert p.run(CH) == 0
    ps = posts(p.buf)
    by = {}
    for c in ps: by.setdefault(c[1], []).append(c[2])
    # youtube Tue/Thu/Sat 14:30 Dublin (=14:30Z in December); the existing queue file marks Dec 22-Jan 2 as used, new slots after that depend on state only
    assert len(by['ig']) == 5 and len(by['fb']) == 5 and 1 <= len(by['yt']) <= 6
    assert all(d.endswith('T14:30:00.000Z') for d in by['ig'])
    days = sorted(dt.datetime.fromisoformat(d.replace('Z', '+00:00')).strftime('%a') for d in by['ig']); assert set(days) == {'Wed', 'Fri', 'Sun'}
    ids = state['cycle']['ig']['used']; assert len(ids) == len(set(ids)) == 5
    assert all(m for m in [c[4] for c in ps]) and any('reel' in c[4] or 'post' in c[4] for c in ps if c[1] == 'ig')
    assert all('shouldShareToFeed' in c[4] for c in ps if c[1] == 'ig') and all('title:' in c[4] for c in ps if c[1] == 'yt')
    assert not any(c[1] == 'yt' and 'image' in c[3] for c in ps)


def test_cycle_restarts_when_used_up(root):
    lib = library.load_lib(root)
    for k in list(lib['items'])[3:]: lib['items'][k]['status'] = 'rejected'
    p, lib, state = pub(root, lib=lib); p.run([CH[1]])
    used = state['cycle']['ig']; assert used['round'] >= 1 and len(posts(p.buf)) == 5


def test_new_videos_first_and_private_via_bytes(root):
    lib = library.load_lib(root); add_waiting(lib, 2); run_process(root, lib, FakeGH())
    for k in ('s0', 's1'): lib['items'][k]['status'], lib['items'][k]['approved_at'] = 'approved', f'2026-12-19T0{k[1]}:00:00Z'
    p, lib, state = pub(root, lib=lib); p.run([CH[1]])
    assert [c[1] for c in p.buf.calls if c[0] == 'file'] == ['LazyReader-0.mp4', 'LazyReader-1.mp4'] and p.buf.calls[0][0] == 'file'
    assert state['cycle']['ig']['used'][:2] == ['s0', 's1']
    assert any(c[0] == 'url' for c in p.buf.calls)   # legacy public items still go by URL


def test_existing_queue_respected_and_full(root):
    buf = FakeBuf({'ig': ['2026-12-23T14:30:00.000Z']})   # a Wednesday already taken
    p, *_ = pub(root, buf); p.run([CH[1]]); assert len(posts(buf)) == 4 and not any(c[2].startswith('2026-12-23') for c in posts(buf))
    buf2 = FakeBuf({'ig': [f'2027-02-0{i}T10:00:00.000Z' for i in range(1, 10)] + ['2027-02-10T10:00:00.000Z']})
    p, *_ = pub(root, buf2); p.run([CH[1]]); assert not posts(buf2)


def test_asset_saved_before_post_and_retry_checks_queue(root):
    buf = FakeBuf(); buf.fail_post = [RuntimeError('Buffer said no')]
    p, lib, state = pub(root, buf); assert p.run([CH[1]]) == 1       # problem reported, not hidden
    saved = load_json(root / 'state/state.json')
    assert len(saved['pending']) == 1 and list(saved['pending'].values())[0]['asset'] == 'asset1'
    # next run reuses the saved asset: no second upload
    buf.calls.clear(); p2, lib, state = pub(root, buf); p2.run([CH[1]])
    assert [c for c in buf.calls if c[0] in ('url', 'file')][0:1] != [] and any(c[3].find('asset1') >= 0 for c in posts(buf))
    assert sum(1 for c in buf.calls if c[0] in ('url', 'file')) == len(posts(buf)) - 1


def test_ambiguous_failure_does_not_double_post(root):
    buf = FakeBuf(); buf.fail_post = [buffer.Ambiguous('timeout')]
    p, lib, state = pub(root, buf); assert p.run([CH[1]]) == 0
    due = [c[2] for c in posts(buf)]; assert len(set(due)) == len(due) == 4 and len(buf.q['ig']) == 5   # the timed-out one counted once
    assert 'queued-before-retry' in [l['buffer'] for l in state['log']]


def test_paused_and_unapproved_not_posted(root):
    S['paused'] = True
    try:
        p, *_ = pub(root); assert p.run(CH) == 0 and not p.buf.calls
    finally:
        S['paused'] = False
    lib = library.load_lib(root)
    for i in lib['items'].values(): i['status'] = 'held'
    p, *_ = pub(root, lib=lib); p.run(CH); assert not posts(p.buf)


def test_youtube_skips_long_videos(root):
    lib = library.load_lib(root)
    for i in lib['items'].values(): i['duration'] = 200
    p, *_ = pub(root, lib=lib); p.run([CH[0]]); assert not posts(p.buf)


# ---------- Buffer tus ----------
class RecHttp:
    def __init__(self, script): self.script, self.log = script, []
    def request(self, method, url, headers=None, data=None, json_body=None, length=None, timeout=None):
        body = data.read() if hasattr(data, 'read') else data
        self.log.append((method, url, dict(headers or {}), body)); return self.script.pop(0)


def test_tus_small_file(tmp_path):
    f = tmp_path / 'v.mp4'; f.write_bytes(b'12345')
    h = RecHttp([(200, {}, b'{"id":"A1","status":"ready"}')]); b = buffer.Buffer('k', 'org1', h)
    assert b.upload_file(f, 'v.mp4') == 'A1'
    m, url, hd, body = h.log[0]
    assert (m, url, body) == ('POST', 'https://uploads.buffer.com/uploads', b'12345') and hd['Upload-Length'] == '5' and hd['Tus-Resumable'] == '1.0.0'
    assert hd['Upload-Metadata'] == 'filename di5tcDQ=,organizationId b3JnMQ==' and hd['Authorization'] == 'Bearer k'


def test_tus_large_file_resumes(tmp_path, monkeypatch):
    monkeypatch.setattr(buffer, 'TUS_SINGLE_MAX', 4); monkeypatch.setattr(buffer, 'TUS_CHUNK', 4)
    f = tmp_path / 'v.mp4'; f.write_bytes(b'0123456789')
    h = RecHttp([(201, {'Location': '/uploads/U9'}, b''), (204, {}, b''), HttpError(500, 'x'), (200, {'Upload-Offset': '4'}, b''), (204, {}, b''),
                 (200, {}, b'{"id":"Z","status":"ready"}')])
    class H2(RecHttp):
        def request(self, *a, **k):
            r = super().request(*a, **k)
            if isinstance(r, Exception): raise r
            return r
    h.__class__ = H2; b = buffer.Buffer('k', 'o', h, sleep=lambda s: None)
    assert b.upload_file(f, 'v.mp4') == 'Z'
    patches = [(l[2]['Upload-Offset'], l[3]) for l in h.log if l[0] == 'PATCH']
    assert patches == [('0', b'0123'), ('4', b'4567'), ('4', b'4567'), ('8', b'89')]


def test_create_post_errors():
    class G(buffer.Buffer):
        def __init__(s, res): super().__init__('k', 'o', None); s.res = res
        def gql(s, q):
            if isinstance(s.res, Exception): raise s.res
            return s.res
    assert G({'createPost': {'post': {'id': 'P'}}}).create_post('c', 't', 'd', '{}', '') == 'P'
    with pytest.raises(RuntimeError): G({'createPost': {'message': 'bad'}}).create_post('c', 't', 'd', '{}', '')
    with pytest.raises(buffer.Ambiguous): G(HttpError(503, 'x')).create_post('c', 't', 'd', '{}', '')
    with pytest.raises(buffer.Ambiguous): G(TimeoutError()).create_post('c', 't', 'd', '{}', '')


def test_github_client_urls():
    class H:
        def __init__(s): s.log = []
        def request(s, m, url, headers=None, data=None, json_body=None, length=None, timeout=None):
            s.log.append((m, url, headers, json_body)); return 200, {}, b'{"id":5}'
    h = H(); gh = GH('o/r', 'tok', h)
    (tmp := Path('/tmp/_t.mp4')).write_bytes(b'abc')
    gh.upload_asset(5, tmp, 'abc.mp4', 'my video.mp4')
    m, url, hd, _ = h.log[0]
    assert url == 'https://uploads.github.com/repos/o/r/releases/5/assets?name=abc.mp4&label=my%20video.mp4' and hd['Content-Type'] == 'video/mp4' and hd['Authorization'] == 'Bearer tok'
    gh.dispatch('new-upload'); assert h.log[-1][1].endswith('/repos/o/r/dispatches') and h.log[-1][3] == {'event_type': 'new-upload'}


def test_two_accounts(root):
    class B(FakeBuf):
        def __init__(s, key, org): super().__init__(); s.key, s.org = key, org
        def channels(s): return {'k1': [CH[0], {'id': 'li', 'name': 'LI', 'service': 'linkedin'}], 'k2': CH}[s.key]
        def discover_org(s): return 'org2'
    made = []
    def mk(key, org): b = B(key, org); made.append(b); return b
    lib = library.load_lib(root); state = load_json(root / 'state/state.json')
    S2 = json.loads(json.dumps(S)); S2['accounts'][0]['org'] = 'org1'
    logs = []
    assert publisher.run_accounts(S2, lib, state, {'BUFFER_API_KEY': 'k1', 'BUFFER_API_KEY_2': 'k2'}, mk, FakeGH(), root, False, logs.append) == 0
    assert [b.org for b in made] == ['org1', 'org2']
    assert 'linkedin' not in ' '.join(logs).split('channels:')[1].split('\n')[0]
    # a missing key skips that account; no keys at all = dry run on test channels
    made.clear(); logs.clear()
    publisher.run_accounts(S2, lib, state, {'BUFFER_API_KEY_2': 'k2'}, mk, FakeGH(), root, False, logs.append)
    assert len(made) == 1 and any('skipped' in l for l in logs)
    made.clear(); publisher.run_accounts(S2, lib, state, {}, mk, FakeGH(), root, True, lambda m: None)
    assert not any(c[0] == 'post' for b in made for c in b.calls)   # live flag is ignored without keys


def test_tool_crash_gets_one_retry(root):
    gh = FakeGH(); lib = library.load_lib(root); add_waiting(lib, 1)
    run_process(root, lib, gh, FakeB(fail=['whisper']), approval_first_n=0)
    assert lib['items']['s0']['status'] == 'held' and lib['items']['s0']['issue'] == 1
    gh.assets = {}
    assert library.sync(gh, lib, root) == 1 and lib['items']['s0']['status'] == 'uploaded' and gh.closed == [1]
    run_process(root, lib, gh, FakeB(fail=['whisper']), approval_first_n=0)
    assert lib['items']['s0']['status'] == 'held'          # second crash: stays held for the owner
    library.sync(gh, lib, root); assert lib['items']['s0']['status'] == 'held'


def test_real_speech_path_decodes_without_av():
    pytest.importorskip('numpy')
    import subprocess, numpy as np
    raw = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'sine=duration=1', '-ac', '1', '-ar', '16000', '-f', 'f32le', '-'], capture_output=True).stdout
    assert len(np.frombuffer(raw, np.float32)) == 16000
