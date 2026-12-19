import re


def check(meta, settings):
    """Return list of reasons to hold a video. Empty list = nothing found."""
    reasons = []
    a = meta.get('analysis', {})
    if not a.get('ok'):
        reasons.append('analysis failed: ' + '; '.join(a.get('errors', ['unknown'])))
    w, h = a.get('width') or 0, a.get('height') or 0
    if w and h and w >= h:
        reasons.append(f'landscape or square ({w}x{h}): Shorts and Reels need vertical')
    if (a.get('duration') or 0) > settings.get('max_seconds', 180):
        reasons.append(f"longer than {settings.get('max_seconds', 180)} s (YouTube Shorts limit)")
    blob = ' \n'.join([meta.get('transcript', {}).get('text', ''), meta.get('ocr', {}).get('text', ''),
                       meta.get('vision', {}).get('description', '')]).lower()
    for label, pats in settings.get('hold_patterns', {}).items():
        for p in pats:
            m = re.search(p, blob, re.I)
            if m:
                reasons.append(f'{label}: found "{m.group(0)}"')
                break
    if not meta.get('app') and not re.search(r'lazy\s?reader', blob + ' ' + meta.get('source_name', ''), re.I):
        reasons.append('no "Lazy Reader" in file name, speech or on-screen text: may be another app, or the app name is not shown')
    for c in settings.get('competitors', []):
        if re.search(r'(?<!\w)' + re.escape(c.lower()) + r'(?!\w)', blob):
            reasons.append(f'competitor name: "{c}"')
            break
    if meta.get('transcript', {}).get('lang') in ('hi', 'gu') or meta.get('lang') in ('hi', 'gu'):
        m = re.search(settings.get('hindi_gujarati_pdf_pattern', r'\bpdf\b'), blob, re.I)
        if m:
            reasons.append('Hindi/Gujarati video mentions PDF (Hindi/Gujarati PDF import must not be claimed)')
    return reasons
