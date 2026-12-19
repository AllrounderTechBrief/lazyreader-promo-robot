import os, sys, json, argparse
from pathlib import Path
from .common import ROOT, load_json, save_json


def env_gh(settings):
    from .github import GH
    return GH(os.environ.get('GITHUB_REPOSITORY') or settings['repo'], os.environ['GITHUB_TOKEN'])


def out(k, v):
    f = os.environ.get('GITHUB_OUTPUT')
    if f:
        with open(f, 'a') as fh:
            fh.write(f'{k}={v}\n')
    print(f'{k}={v}')


def main(argv=None):
    ap = argparse.ArgumentParser(prog='promo')
    ap.add_argument('cmd', choices=['sync', 'analyze', 'decide', 'publish', 'import-legacy', 'uploader', 'inventory'])
    ap.add_argument('args', nargs='*')
    ap.add_argument('--dry', action='store_true', help='force a dry run')
    a = ap.parse_args(argv)
    S = load_json(ROOT / 'config/settings.json')
    from . import library
    if a.cmd == 'uploader':
        from . import uploader; return uploader.main(a.args)
    if a.cmd == 'import-legacy':
        from . import migrate; print(migrate.run(*a.args)); return 0
    lib = library.load_lib()
    if a.cmd == 'inventory':
        from collections import Counter
        print(json.dumps(Counter((i['source'], i['status']) for i in lib['items'].values()).most_common(), default=str)); return 0
    gh = env_gh(S)
    if a.cmd == 'sync':
        library.write_skip()
        n = library.sync(gh, lib); library.save_lib(lib); out('pending', n); return 0
    if a.cmd == 'analyze':
        import yaml
        from .textmaker import Backends
        brand = yaml.safe_load(open(ROOT / 'config/lazyreader-brand.yml', encoding='utf-8'))
        library.process(gh, lib, S, Backends(S), brand); library.save_lib(lib); return 0
    if a.cmd == 'decide':
        ev = json.load(open(os.environ['GITHUB_EVENT_PATH']))
        print(library.decide(gh, lib, ev['issue']['number'], ev['comment']['user']['login'], ev['comment']['body'], S['owner'])); return 0
    if a.cmd == 'publish':
        from .buffer import Buffer
        from .publisher import run_accounts
        live = not S.get('dry_run', True) and not a.dry
        if not live:
            print('DRY RUN: nothing is posted and nothing is saved. This is what the robot would do:')
        state = load_json(ROOT / 'state/state.json', {'cycle': {}, 'pending': {}, 'log': []})
        return run_accounts(S, lib, state, os.environ, Buffer, gh, ROOT, live)


if __name__ == '__main__':
    sys.exit(main())
