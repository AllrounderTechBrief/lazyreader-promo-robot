"""Library bookkeeping: sync release assets, analyse new videos, apply owner decisions."""
import re, time, tempfile, shutil
from pathlib import Path
from . import textmaker
from .common import ROOT, load_json, save_json

LIB = 'data/library.json'
USAGE = 'state/usage.json'
SKIP = 'data/skip.json'
MANIFEST = 'data/manifest.json'


def now():
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())


def load_lib(root=ROOT):
    lib = load_json(Path(root) / LIB, None) or {}
    lib.setdefault('items', {}); lib.setdefault('meta', {'review_slots_used': 0})
    return lib


def save_lib(lib, root=ROOT):
    save_json(Path(root) / LIB, lib)


def write_skip(root=ROOT):
    """Names the PC uploader need not upload (already decided). 'recheck' files are not listed."""
    m = load_json(Path(root) / MANIFEST, {'files': {}})
    keys = sorted(f'{n}|{v["size"]}' for n, v in m['files'].items() if v['status'] in ('rejected', 'duplicate', 'ignored', 'added'))
    save_json(Path(root) / SKIP, keys)


def sync(gh, lib, root=ROOT):
    """Add release assets that the library does not know yet. Returns number of items waiting for analysis."""
    manifest = load_json(Path(root) / MANIFEST, {'files': {}})['files']
    known = {i['asset_id'] for i in lib['items'].values() if i.get('asset_id')}
    for name, a in gh.library_assets().items():
        if a.get('state') != 'uploaded' or a['id'] in known:
            continue
        sha = name.rsplit('.', 1)[0]
        label = a.get('label') or name
        if sha in lib['items']:
            lib['items'][sha]['names'] = sorted(set(lib['items'][sha]['names'] + [label])); continue
        it = dict(id=sha, source='folder', names=[label], size=a['size'], tag=a['_release'], asset_name=name, asset_id=a['id'],
                  status='uploaded', first_seen=now(), kind='video', ai=False)
        d = manifest.get(label)
        if d and d['size'] == a['size']:
            st = d['status']
            if st in ('rejected', 'duplicate', 'ignored'):
                it['status'], it['reason'] = st, d.get('reason', 'decided earlier')
            elif st == 'added':
                it['status'], it['reason'] = 'duplicate', 'derived versions are already in the library'
            elif st == 'recheck':
                it['recheck'], it['reason'] = True, d.get('reason', '')
        lib['items'][sha] = it
    for it in lib['items'].values():   # one automatic retry for videos held only because a tool crashed
        m = load_json(Path(root) / it['meta'], None) if it.get('meta') else None
        if it['status'] == 'held' and m and not it.get('retried') and all(r.startswith('analysis') for r in m['hold']):
            it['status'], it['retried'] = 'uploaded', True
            if it.get('issue'):
                gh.comment(it['issue'], 'The analysis tool crashed, so this was not a real warning. Trying again automatically.'); gh.close_issue(it['issue'])
            it.pop('issue', None)
    return sum(1 for i in lib['items'].values() if i['status'] == 'uploaded')


def month_seconds(root=ROOT):
    return load_json(Path(root) / USAGE, {}).get(time.strftime('%Y-%m'), 0)


def add_usage(sec, root=ROOT):
    u = load_json(Path(root) / USAGE, {}); k = time.strftime('%Y-%m')
    u[k] = round(u.get(k, 0) + sec, 1); save_json(Path(root) / USAGE, u)


PEOPLE = re.compile(r'\b(person|people|man|men|woman|women|boy|girl|child|children|family|father|mother|son|daughter)\b', re.I)


def preview(it, meta):
    t = meta['texts']; a = meta['analysis']
    lines = [f"**File:** {', '.join(it['names'])}", f"**Length:** {a.get('duration', 0):.0f} s, {a.get('width')}x{a.get('height')}, language `{meta.get('lang')}`",
             f"**Text made by:** {meta.get('text_source')}"]
    if it.get('recheck'):
        lines.append(f"**Re-check:** rejected earlier ({it.get('reason', '')}). The claims JP confirmed since are allowed; please judge the rest.")
    if meta['hold']:
        lines.append('**HELD because:**\n' + '\n'.join(f'- {r}' for r in meta['hold']))
    if PEOPLE.search(meta['vision'].get('description', '')):
        lines.append('**People seen on screen:** yes. The robot cannot tell if they are real or AI. Reply `ok ai` if they are AI-generated.')
    lines += [f"**YouTube title:** {t['titles'][0]}", '**Caption (YouTube/Instagram/Facebook):**\n```\n' + t['captions'][0] + '\n```',
              '**What the robot heard/read:**\n> ' + (meta['transcript'].get('text', '')[:300] or '(nothing spoken)').replace('\n', ' ') +
              '\n> On screen: ' + (meta['ocr'].get('text', '')[:200] or '(none)').replace('\n', ' '),
              '\nReply `ok` to allow posting, or `no` to reject. Only the repository owner can answer.']
    return '\n\n'.join(lines)


def process(gh, lib, settings, backends, brand, root=ROOT, log=print):
    """Analyse waiting items (max per run, monthly minutes cap). Returns number processed."""
    tm = settings['textmaker']; done = 0
    cap = tm['minutes_cap_per_month'] * 60
    for it in sorted([i for i in lib['items'].values() if i['status'] == 'uploaded'], key=lambda i: i['first_seen']):
        if done >= tm['max_items_per_run']:
            log('run limit reached; the rest waits for the next run'); break
        if month_seconds(root) >= cap:
            log('monthly text-maker minutes used up; waiting for next month'); break
        tmp = Path(tempfile.mkdtemp(prefix='tm_'))
        try:
            f = tmp / it['asset_name']
            gh.download_asset(it['asset_id'], f)
            meta = textmaker.build(f, it['id'], it['names'][0], backends, settings, brand, tmp / 'fr')
        except Exception as e:
            log(f"analysis crashed for {it['names'][0]}: {e}")
            meta = {'analysis': {'ok': False, 'errors': [str(e)]}, 'transcript': {'lang': '', 'text': ''}, 'ocr': {'text': ''}, 'vision': {'description': ''},
                    'texts': {'titles': [''], 'captions': [''], 'short': [''], 'linkedin': ['']}, 'hold': [f'analysis crashed: {e}'], 'seconds': 0, 'lang': 'en'}
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        add_usage(meta.get('seconds', 0), root)
        save_json(Path(root) / 'metadata' / it['id'] / 'metadata.json', meta)
        if meta.get('app'):
            it['app'] = meta['app']
        it['meta'] = f"metadata/{it['id']}/metadata.json"; it['lang'] = meta.get('lang', 'en'); it['duration'] = meta['analysis'].get('duration')
        needs_owner = bool(meta['hold']) or it.get('recheck') or meta.get('ask_owner')
        if not needs_owner and lib['meta']['review_slots_used'] < settings['approval_first_n']:
            lib['meta']['review_slots_used'] += 1; needs_owner = True
        if needs_owner:
            it['status'] = 'held' if meta['hold'] else 'pending_approval'
            title = ('HELD: ' if meta['hold'] else 'Approve: ') + it['names'][0]
            it['issue'] = gh.create_issue(title, preview(it, meta))
        else:
            it['status'], it['approved_at'], it['approved_by'] = 'approved', now(), 'auto'
        done += 1
        save_lib(lib, root)
    return done


def decide(gh, lib, number, user, body, owner, root=ROOT):
    """Owner reply on an issue: 'ok' / 'no' (+ optional 'ai')."""
    if user.lower() != owner.lower():
        return 'ignored: not the owner'
    it = next((i for i in lib['items'].values() if i.get('issue') == number), None)
    if not it or it['status'] not in ('pending_approval', 'held'):
        return 'ignored: no waiting video for this issue'
    words = re.findall(r'[a-z]+', body.lower())
    if not words or words[0] not in ('ok', 'no'):
        return 'ignored: reply must start with ok or no'
    if words[0] == 'ok':
        it['status'], it['approved_at'], it['approved_by'] = 'approved', now(), 'owner'
        it['ai'] = 'ai' in words[1:2]
        msg = 'Approved' + (' (marked AI-generated)' if it['ai'] else '') + '. It joins the posting rotation.'
    else:
        it['status'], it['reason'] = 'rejected', 'rejected by owner'
        msg = 'Rejected. It will not be posted.'
    gh.comment(number, msg); gh.close_issue(number)
    save_lib(lib, root)
    return msg
