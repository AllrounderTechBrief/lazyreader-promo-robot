"""One-time import of the EditPilot robot's reviewed items and state, and of the old manifest decisions."""
import sys
from pathlib import Path
from .common import ROOT, load_json, save_json
from . import library

OTHER_APP = {  # name: size, found in the promo folder on 19 Dec 2026 but not Lazy Reader
    'Media Valut how it works.mp4': 8819579, 'Media Valut how it works1.mp4': 39799581, 'Vault Studio tutorial 9x16.mp4': 6664331,
    'VistaImageStudio_4x5_Insta_Feed.mp4': 8688697, 'VistaImageStudio_9x16_Reels_TikTok.mp4': 9949444,
    'VistaImageStudio_Reel_9x16_FullScreen.mp4': 9921605, 'Vistaimagestudio ads.mp4': 34049316}
EXTRA = {
    'hi-ai-father-son-listen-9x16.mp4': (14037115, 'duplicate', 'Claude-made resize of the father-son video; already in the library as lr-hi-ai-father-son-listen-9x16'),
    'hi-ai-father-son-listen-16x9.mp4': (16444628, 'rejected', 'landscape: not used for Shorts')}
RECHECK = ['LazyReader-Promo-EN-9x16.mp4', 'LazyReader-Promo-HI-9x16.mp4', 'LazyReader-Promo-GU-9x16.mp4']


def run(posts_json, state_json, manifest_json, root=ROOT):
    root = Path(root)
    lib = library.load_lib(root)
    for p in load_json(posts_json):
        lib['items'].setdefault(p['id'], dict(
            id=p['id'], source='legacy', names=[p['id']], app=p['app'], kind=p['kind'], lang=p['lang'], url=p['url'], ai=bool(p.get('ai')),
            alt=p.get('alt', ''), status='approved', first_seen=library.now(),
            texts={k: p[k] for k in ('titles', 'captions', 'short', 'linkedin') if p.get(k)}))
    library.save_lib(lib, root)
    old = load_json(state_json, {'used': {}})
    st = load_json(root / 'state/state.json', {'cycle': {}, 'pending': {}, 'log': []})
    for cid, used in old['used'].items():
        cyc = st['cycle'].setdefault(cid, {'used': [], 'round': 0})
        cyc['used'] = sorted(set(cyc['used']) | set(used))
    st['legacy_log'] = old.get('log', [])[-100:]
    save_json(root / 'state/state.json', st)
    man = load_json(manifest_json)
    for n in RECHECK:
        d = man['files'][n]
        d['status'] = 'recheck'
        d['reason'] = 'rejected before for: ' + d['reason']
    for n, sz in OTHER_APP.items():
        man['files'].setdefault(n, dict(size=sz, status='ignored', reason='other app (Media Vault, Vault Studio or Vista Image Studio): posted by their own lists, not by the Lazy Reader robot'))
    for n, (sz, st, why) in EXTRA.items():
        man['files'].setdefault(n, dict(size=sz, status=st, reason=why))
    save_json(root / 'data/manifest.json', man)
    library.write_skip(root)
    return len(lib['items'])


if __name__ == '__main__':
    print(run(*sys.argv[1:4]))
