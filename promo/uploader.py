"""PC uploader. Reads the promo folder (read only), uploads new videos to private GitHub Releases. No AI here."""
import os, sys, json, time, ctypes, getpass
from pathlib import Path
from .common import load_json, save_json, sha256_file
from .github import GH

APP = 'LazyReaderPromo'
DEFAULTS = {
    'folder': r'C:\AV\Lazy-Reader\Promo Videos and images',
    'repo': 'AllrounderTechBrief/lazyreader-promo-robot',
    'extensions': ['.mp4', '.mov', '.m4v', '.webm'],
    'stable_seconds': 30,
    'max_bytes': 2 * 1024 ** 3 - 1,
    'retries': 3,
}


def appdir():
    base = os.environ.get('APPDATA') or os.path.join(os.path.expanduser('~'), '.config')
    p = Path(base) / APP
    p.mkdir(parents=True, exist_ok=True)
    return p


def load_config(d=None):
    d = d or appdir()
    cfg = dict(DEFAULTS)
    cfg.update(load_json(d / 'config.json', {}) or {})
    return cfg


# ---- token: Windows DPAPI (only this Windows user can read it) ----
class _Blob(ctypes.Structure):
    _fields_ = [('cbData', ctypes.c_uint32), ('pbData', ctypes.POINTER(ctypes.c_char))]


def _dpapi(data, protect):
    inb = _Blob(len(data), ctypes.cast(ctypes.create_string_buffer(data, len(data)), ctypes.POINTER(ctypes.c_char)))
    out = _Blob()
    fn = ctypes.windll.crypt32.CryptProtectData if protect else ctypes.windll.crypt32.CryptUnprotectData
    if not fn(ctypes.byref(inb), None, None, None, None, 0, ctypes.byref(out)):
        raise OSError('DPAPI failed')
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def save_token(token, d=None):
    d = d or appdir()
    raw = token.strip().encode()
    if os.name == 'nt':
        raw = _dpapi(raw, True)
    (d / 'token.dat').write_bytes(raw)
    try:
        os.chmod(d / 'token.dat', 0o600)
    except OSError:
        pass


def load_token(d=None):
    d = d or appdir()
    f = d / 'token.dat'
    if not f.exists():
        return os.environ.get('PROMO_GH_TOKEN', '')
    raw = f.read_bytes()
    return (_dpapi(raw, False) if os.name == 'nt' else raw).decode().strip()


# ---- lock: one upload run at a time ----
class Lock:
    def __init__(self, path, stale=12 * 3600):
        self.path, self.stale = Path(path), stale

    def __enter__(self):
        if self.path.exists() and time.time() - self.path.stat().st_mtime > self.stale:
            self.path.unlink()
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            raise RuntimeError('another sync is already running')
        os.write(fd, str(os.getpid()).encode()); os.close(fd)
        return self

    def __exit__(self, *a):
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass


class Uploader:
    def __init__(self, cfg, gh, logf=print, dry_run=False, sleep=time.sleep, state_dir=None):
        self.cfg, self.gh, self.log, self.dry, self.sleep = cfg, gh, logf, dry_run, sleep
        self.dir = state_dir or appdir()
        self.state = load_json(self.dir / 'state.json', {'files': {}}) or {'files': {}}

    def scan(self):
        root = Path(self.cfg['folder'])
        exts = set(self.cfg['extensions'])
        return sorted(p for p in root.rglob('*') if p.is_file() and p.suffix.lower() in exts)

    def is_stable(self, p):
        a = p.stat()
        if time.time() - a.st_mtime < self.cfg['stable_seconds']:
            return False
        self.sleep(min(2, self.cfg['stable_seconds']))
        b = p.stat()
        return (a.st_size, a.st_mtime_ns) == (b.st_size, b.st_mtime_ns)

    def sha(self, p):
        st = p.stat()
        rec = self.state['files'].get(str(p))
        if rec and rec['size'] == st.st_size and rec['mtime'] == st.st_mtime_ns:
            return rec['sha']
        s = sha256_file(p)
        self.state['files'][str(p)] = {'size': st.st_size, 'mtime': st.st_mtime_ns, 'sha': s}
        return s

    def skip_set(self):
        try:
            txt = self.gh.file_text('data/skip.json')
            return set(json.loads(txt)) if txt else set()
        except Exception as e:
            self.log(f'could not read skip list ({e}); continuing without it')
            return set()

    def put(self, p, sha, name, label, existing):
        stale = existing.get(name)
        if stale:  # earlier attempt that did not finish
            self.gh.delete_asset(stale['id'])
        rel = self.gh.release_with_room()
        last = None
        for i in range(self.cfg['retries']):
            try:
                a = self.gh.upload_asset(rel['id'], p, name, label)
                if a.get('state', 'uploaded') != 'uploaded':
                    raise RuntimeError(f"asset state {a.get('state')}")
                return a
            except Exception as e:
                last = e
                self.log(f'  attempt {i + 1} failed: {e}')
                self.sleep(5 * (i + 1))
                try:  # remove half-finished asset before retry
                    cur = self.gh.library_assets().get(name)
                    if cur and cur.get('state') != 'uploaded':
                        self.gh.delete_asset(cur['id'])
                except Exception:
                    pass
        raise last

    def run(self):
        stats = dict(uploaded=0, present=0, skipped=0, waiting=0, failed=0, would=0)
        files = self.scan()
        self.log(f'{"DRY RUN: " if self.dry else ""}{len(files)} video file(s) in {self.cfg["folder"]}')
        skip = self.skip_set()
        existing = self.gh.library_assets()
        have = {n.rsplit('.', 1)[0] for n, a in existing.items() if a.get('state') == 'uploaded'}
        seen = set()
        for p in files:
            rel = str(p.relative_to(self.cfg['folder'])).replace('\\', '/')
            size = p.stat().st_size
            if f'{p.name}|{size}' in skip:
                stats['skipped'] += 1; self.log(f'skip (already decided): {rel}'); continue
            if size > self.cfg['max_bytes']:
                stats['skipped'] += 1; self.log(f'skip (over 2 GiB): {rel}'); continue
            if size == 0 or not self.is_stable(p):
                stats['waiting'] += 1; self.log(f'wait (still being written): {rel}'); continue
            try:
                s = self.sha(p)
            except OSError as e:
                stats['waiting'] += 1; self.log(f'wait (cannot read yet): {rel} ({e})'); continue
            if s in have or s in seen:
                stats['present'] += 1; self.log(f'already there: {rel}'); seen.add(s); continue
            seen.add(s)
            name = s + p.suffix.lower()
            if self.dry:
                stats['would'] += 1; self.log(f'would upload: {rel} ({size / 1e6:.1f} MB)'); continue
            self.log(f'uploading: {rel} ({size / 1e6:.1f} MB)')
            try:
                self.put(p, s, name, p.name, existing)
                stats['uploaded'] += 1
            except Exception as e:
                stats['failed'] += 1; self.log(f'FAILED: {rel}: {e}')
        save_json(self.dir / 'state.json', self.state)
        if stats['uploaded']:
            try:
                self.gh.dispatch('new-upload')
            except Exception as e:
                self.log(f'could not wake the text maker ({e}); it also runs daily')
        self.log('done: ' + ', '.join(f'{k}={v}' for k, v in stats.items()))
        return stats


# ---- Task Scheduler ----
TASK_XML = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Triggers>
    <LogonTrigger><Enabled>true</Enabled></LogonTrigger>
    <SessionStateChangeTrigger><Enabled>true</Enabled><StateChange>SessionUnlock</StateChange></SessionStateChangeTrigger>
    <EventTrigger><Enabled>true</Enabled><Subscription>&lt;QueryList&gt;&lt;Query Id="0" Path="System"&gt;&lt;Select Path="System"&gt;*[System[Provider[@Name='Microsoft-Windows-Power-Troubleshooter'] and EventID=1]]&lt;/Select&gt;&lt;/Query&gt;&lt;/QueryList&gt;</Subscription></EventTrigger>
    <TimeTrigger><StartBoundary>2026-01-01T00:00:00</StartBoundary><Enabled>true</Enabled><Repetition><Interval>PT6H</Interval></Repetition></TimeTrigger>
  </Triggers>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries><StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable><ExecutionTimeLimit>PT12H</ExecutionTimeLimit>
  </Settings>
  <Actions><Exec><Command>{exe}</Command><Arguments>--sync</Arguments></Exec></Actions>
</Task>
"""


def render_task_xml(exe):
    from xml.sax.saxutils import escape
    return TASK_XML.format(exe=escape(exe))


def install_tasks(exe=None):
    import subprocess, tempfile
    exe = exe or sys.executable
    xml = render_task_xml(exe)
    f = Path(tempfile.gettempdir()) / 'lrp_task.xml'
    f.write_text(xml, encoding='utf-16')
    r = subprocess.run(['schtasks', '/Create', '/TN', APP, '/XML', str(f), '/F'], capture_output=True, text=True)
    f.unlink(missing_ok=True)
    return r.returncode == 0, (r.stdout + r.stderr).strip()


def make_logger(d=None):
    d = d or appdir()
    lf = d / 'uploader.log'
    if lf.exists() and lf.stat().st_size > 2_000_000:
        lf.replace(d / 'uploader.old.log')

    def log(msg):
        line = time.strftime('%Y-%m-%d %H:%M:%S ') + str(msg)
        with open(lf, 'a', encoding='utf-8') as f:
            f.write(line + '\n')
        print(line)
    return log


def do_sync(dry_run=False, logf=None):
    d = appdir()
    log = logf or make_logger(d)
    cfg = load_config(d)
    tok = load_token(d)
    if not tok:
        log('No GitHub token yet. Open the app and press "Set GitHub token".')
        return None
    try:
        with Lock(d / 'sync.lock'):
            return Uploader(cfg, GH(cfg['repo'], tok), log, dry_run, state_dir=d).run()
    except RuntimeError as e:
        log(str(e))
    except Exception as e:
        log(f'ERROR: {e}')


def gui():
    import threading, tkinter as tk
    from tkinter import scrolledtext, simpledialog, messagebox
    d = appdir(); logfile = make_logger(d)
    root = tk.Tk(); root.title('Lazy Reader promo uploader'); root.geometry('760x460')
    box = scrolledtext.ScrolledText(root, state='disabled', font=('Consolas', 9)); 
    bar = tk.Frame(root); bar.pack(fill='x', padx=6, pady=6); box.pack(fill='both', expand=True, padx=6, pady=(0, 6))

    def log(m):
        logfile(m)
        root.after(0, lambda: (box.config(state='normal'), box.insert('end', str(m) + '\n'), box.see('end'), box.config(state='disabled')))

    def run(dry):
        threading.Thread(target=lambda: do_sync(dry, log), daemon=True).start()

    def token():
        t = simpledialog.askstring('GitHub token', 'Paste the GitHub token (it is stored encrypted for this Windows user):', show='*', parent=root)
        if t:
            save_token(t); log('Token saved.')

    def tasks():
        ok, msg = install_tasks(sys.executable if getattr(sys, 'frozen', False) else sys.argv[0])
        log(('Schedule installed. ' if ok else 'Schedule failed: ') + msg)

    for txt, fn in [('Sync now', lambda: run(False)), ('Dry run', lambda: run(True)), ('Set GitHub token', token), ('Install schedule', tasks)]:
        tk.Button(bar, text=txt, command=fn, width=16).pack(side='left', padx=4)
    log(f'Folder: {load_config(d)["folder"]}  |  Log: {d / "uploader.log"}')
    root.mainloop()


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if '--sync' in argv:
        do_sync(False)
    elif '--dry-run' in argv:
        do_sync(True)
    elif '--install-tasks' in argv:
        print(install_tasks(sys.executable if getattr(sys, 'frozen', False) else sys.argv[0]))
    else:
        gui()


if __name__ == '__main__':
    main()
