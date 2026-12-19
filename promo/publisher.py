"""Plans and posts through Buffer. Dry run is the default (settings.dry_run) and also happens when no key is present."""
import datetime as dt, os, random, tempfile, shutil, time
from pathlib import Path
from zoneinfo import ZoneInfo
from .common import ROOT, load_json, save_json
from .buffer import Buffer, Ambiguous, q

DAYS = {'Mon': 0, 'Tue': 1, 'Wed': 2, 'Thu': 3, 'Fri': 4, 'Sat': 5, 'Sun': 6}
SHORT_FIELD = {}   # services that would use the short text; none of the three current channels do


def texts_of(it, root=ROOT):
    if it.get('meta'):
        m = load_json(Path(root) / it['meta'], None)
        if m:
            return m['texts']
    return it.get('texts') or {}


def eligible(it, plan, service, root=ROOT):
    if it['status'] != 'approved' or it['kind'] not in plan['kinds']:
        return False
    if service == 'youtube' and (it.get('duration') or 0) > 180:
        return False
    t = texts_of(it, root)
    return bool(t.get('captions')) and (service != 'youtube' or bool(t.get('titles')))


def pick(lib, state, cid, plan, service, rng, root=ROOT):
    """New (owner-approved, never posted) videos first; then random without repeats until the cycle is used up."""
    cyc = state['cycle'].setdefault(cid, {'used': [], 'round': 0})
    for attempt in range(2):
        left = [i for i in lib['items'].values() if eligible(i, plan, service, root) and i['id'] not in cyc['used']]
        if left:
            new = sorted([i for i in left if i.get('source') == 'folder' and i.get('approved_at')], key=lambda i: i['approved_at'])
            return (new[0] if new else rng.choice(sorted(left, key=lambda i: i['id']))), cyc
        if not cyc['used']:
            return None, cyc
        cyc['used'], cyc['round'] = [], cyc['round'] + 1   # cycle finished: start the next one
    return None, cyc


def gql_meta(service, it, title, text):
    ai = str(bool(it.get('ai'))).lower()
    if service == 'youtube':
        return 'metadata:{youtube:{type:short,title:%s,categoryId:"28",madeForKids:false,privacy:public,isAiGenerated:%s}}' % (q(title), ai)
    if service == 'instagram':
        return 'metadata:{instagram:{type:%s,shouldShareToFeed:true,isAiGenerated:%s}}' % ('reel' if it['kind'] == 'video' else 'post', ai)
    if service == 'facebook':
        return 'metadata:{facebook:{type:%s}}' % ('reel' if it['kind'] == 'video' else 'post')
    return ''


class Publisher:
    def __init__(self, settings, lib, state, buffer, gh=None, root=ROOT, live=False, log=print, now=None, seed=None):
        self.S, self.lib, self.state, self.buf, self.gh = settings, lib, state, buffer, gh
        self.root, self.live, self.log = Path(root), live, log
        self.tz = ZoneInfo(settings['timezone']); self.now = now or dt.datetime.now(self.tz)
        self.rng = random.Random(seed if seed is not None else self.now.isoformat()[:13])
        self.state.setdefault('pending', {}); self.state.setdefault('log', []); self.state.setdefault('cycle', {})

    def checkpoint(self):
        if self.live:
            save_json(self.root / 'state/state.json', self.state)

    def video_source(self, it):
        """Returns asset id on Buffer. Public legacy items by URL, private folder items by tus bytes."""
        if it.get('url'):
            return self.buf.upload_url(it['url'])
        tmp = Path(tempfile.mkdtemp(prefix='pub_'))
        try:
            f = self.gh.download_asset(it['asset_id'], tmp / it['asset_name'])
            return self.buf.upload_file(f, it['names'][0])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def already_queued(self, cid, when):
        want = when.astimezone(dt.timezone.utc)
        for d in self.buf.queued(cid):
            if abs((dt.datetime.fromisoformat(d.replace('Z', '+00:00')) - want).total_seconds()) < 60:
                return True
        return False

    def make(self, service, cid, plan, it, cyc, when):
        t = texts_of(it, self.root)
        n = cyc['round']
        title = t['titles'][n % len(t['titles'])] if t.get('titles') else ''
        text = t['captions'][n % len(t['captions'])]
        self.log(f"  {when:%a %d %b %H:%M}  {it.get('app', 'Lazy Reader')} · {it['kind']} · {title or text.splitlines()[0][:70]}")
        key = f"{cid}|{when.isoformat()}"
        if self.live:
            rec = self.state['pending'].get(key)
            if rec is None:
                if self.already_queued(cid, when):
                    self.log('    something is already queued at this time; left alone'); return False
                rec = self.state['pending'][key] = {'item': it['id'], 'asset': None, 'at': self.now.isoformat()}
            if not rec.get('asset'):
                rec['asset'] = self.video_source(it)
                self.checkpoint()          # asset id is saved before the post is created
            aid = rec['asset']
            asset = '{video:{id:%s}}' % q(aid) if it['kind'] == 'video' else '{image:{id:%s,metadata:{altText:%s}}}' % (q(aid), q(it.get('alt', '')))
            due = when.astimezone(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.000Z')
            try:
                pid = self.buf.create_post(cid, text, due, asset, gql_meta(service, it, title, text))
            except Ambiguous:
                if not self.already_queued(cid, when):
                    raise
                pid = 'queued-before-retry'
            self.state['log'].append(dict(when=when.isoformat(), service=service, item=it['id'], buffer=pid))
            self.state['pending'].pop(key, None)
        cyc['used'].append(it['id'])
        self.checkpoint()
        return True

    def run(self, channels):
        if self.S.get('paused'):
            self.log('Paused in settings.json. Nothing posted.'); return 0
        bad = 0
        for c in channels:
            plan = self.S['channels'].get(c['service'])
            if not plan or c.get('isQueuePaused'):
                self.log(f"{c['service']} {c['name']}: left out"); continue
            self.log(f"{c['service']} · {c['name']}")
            try:
                due = self.buf.queued(c['id']) if getattr(self.buf, 'key', True) else []
                taken = {dt.datetime.fromisoformat(d.replace('Z', '+00:00')).astimezone(self.tz).date() for d in due}
                room = self.S['max_queue'] - len(due)
                h, m = map(int, plan['time'].split(':'))
                for k in range(self.S['weeks_ahead'] * 7):
                    day = self.now.date() + dt.timedelta(k)
                    when = dt.datetime(day.year, day.month, day.day, h, m, tzinfo=self.tz)
                    if day.weekday() not in [DAYS[d] for d in plan['days']] or day in taken or when < self.now + dt.timedelta(minutes=30):
                        continue
                    if room <= 0:
                        self.log('  queue is full'); break
                    it, cyc = pick(self.lib, self.state, c['id'], plan, c['service'], self.rng, self.root)
                    if not it:
                        self.log(f"  {day:%a %d %b}: nothing approved to post, day left free"); continue
                    if self.make(c['service'], c['id'], plan, it, cyc, when):
                        room -= 1
            except Exception as e:
                bad = 1; self.log(f'  PROBLEM: {e}')
        if self.live and not bad:
            self.state['last_ok'] = self.now.isoformat()
        self.state['log'] = self.state['log'][-400:]
        self.checkpoint()
        return bad


def run_accounts(S, lib, state, env, make_buf, gh, root=ROOT, live_allowed=True, log=print):
    """One Publisher run per Buffer account that has a key. Without any key: dry run on the test channels."""
    bad, seen_key = 0, False
    for acc in S['accounts']:
        key = (env.get(acc['key_env']) or '').strip()
        if not key:
            log(f"[{acc['name']}] no key in {acc['key_env']}: skipped"); continue
        seen_key = True
        buf = make_buf(key, acc['org'])
        if acc['org'] == 'auto':
            buf.org = buf.discover_org()
        chans = [c for c in buf.channels() if c['service'] in acc['services'] and c['service'] in S['channels']]
        log(f"[{acc['name']}] channels: " + ', '.join(f"{c['service']} {c['name']}" for c in chans))
        bad |= Publisher(S, lib, state, buf, gh, root, live_allowed, log).run(chans)
    if not seen_key:
        bad |= Publisher(S, lib, state, make_buf('', ''), gh, root, False, log).run(S['test_channels'])
    return bad
