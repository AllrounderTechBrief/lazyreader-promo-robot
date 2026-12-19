"""Media Vault videos get their own fixed texts and always ask the owner."""
import yaml
from pathlib import Path
from promo import textmaker, hold
from promo.common import ROOT, load_json

LR = yaml.safe_load(open(ROOT / 'config/lazyreader-brand.yml', encoding='utf-8'))
S = load_json(ROOT / 'config/settings.json', {})


class Fake:
    def probe(self, p): return dict(width=1080, height=1920, duration=20.0, has_audio=False)
    def frames(self, p, d, n, dur): return ['a']
    def sheet(self, f, o): return o
    def ocr(self, f): return dict(text='Phone full? Media Vault')
    def llm(self, prompt, image=None):
        assert image, 'no model may write Media Vault texts'
        return 'An app window.', 'fake'


def test_media_vault_texts(tmp_path):
    for n, word in (('MediaVault - Short 1 - Phone full 9x16.mp4', 'Phone full'), ('MediaVault - Short 2 - Did every photo make it 9x16.mp4', 'compares phone and drive'),
                    ('MediaVault - Short 3 - Where was this 9x16.mp4', 'GPS')):
        m = textmaker.build('x', 'ab', n, Fake(), S, LR, tmp_path)
        t = m['texts']
        assert word in t['captions'][0] and 'mobile-vault.thestreamic.in' in t['captions'][0]
        assert 'lazyreader' not in str(t).lower() and 'texttospeech' not in str(t).lower() and 'free' not in str(t).lower()
        assert m['hold'] == [] and m['ask_owner'] and m['app'] == 'Media Vault'
        assert hold.check({**m, 'ocr': {'text': t['captions'][0] + t['titles'][0]}}, S) == []


def test_other_names_keep_lazy_reader():
    assert textmaker.brand_for('LazyReader-Short.mp4', LR) is LR
    assert textmaker.brand_for('Vistora 1.5 - Short 1.mp4', LR) is LR
