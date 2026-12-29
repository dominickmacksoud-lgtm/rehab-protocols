"""Generate sitemap.xml from what actually exists on disk.

Replaces the hand-maintained file, whose lastmod dates had drifted two months
stale and which listed /privacy/ and /terms-of-use/ despite both being noindex —
a Search Console warning and wasted crawl budget.

Deliberately omits <changefreq> and <priority>: Google ignores both, so they are
stale noise. Sitemap index is unnecessary at this scale — ~965 URLs is about 2%
of the 50,000-URL limit. Revisit past ~40,000.
"""

import re
import subprocess
from datetime import date
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

from rp_data import ROOT, write_text

SITE = 'https://rehabprotocols.com'
SITEMAP_PATH = ROOT / 'sitemap.xml'

# Hand-maintained pages. Anything noindex is intentionally absent.
STATIC_PAGES = [
    '/', '/guidelines/', '/protocols/', '/pricing/', '/hep/', '/treatment-planner/',
    '/about/', '/contact/', '/requests/',
    '/shoulder/', '/knee/', '/hip/', '/spine/', '/ankle-foot/', '/elbow/', '/wrist-hand/',
]

NOINDEX_RE = re.compile(r'<meta\s+name=["\']robots["\']\s+content=["\'][^"\']*noindex',
                        re.IGNORECASE)


def path_to_file(url_path):
    rel = url_path.strip('/')
    return (ROOT / rel / 'index.html') if rel else (ROOT / 'index.html')


def is_noindex(file_path):
    try:
        return bool(NOINDEX_RE.search(file_path.read_text(encoding='utf-8')))
    except OSError:
        return True


def _git(*args):
    try:
        out = subprocess.run(['git', *args], cwd=ROOT, capture_output=True,
                             text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return ''
    return out.stdout.strip()


def current_lastmods():
    """{url path: lastmod} from the sitemap already on disk."""
    try:
        text = SITEMAP_PATH.read_text(encoding='utf-8')
    except OSError:
        return {}
    return dict(re.findall(
        rf'<loc>{re.escape(SITE)}([^<]*)</loc>\s*<lastmod>([^<]*)</lastmod>', text))


def git_lastmod(rel_path):
    """Date of the last change to a file: today if it is uncommitted, else its
    last commit.

    Not file mtime: a fresh clone resets mtime, which would make every URL claim
    to have changed today.
    """
    if _git('status', '--porcelain', '--', rel_path):
        return date.today().isoformat()
    return _git('log', '-1', '--format=%cs', '--', rel_path) or date.today().isoformat()


def generate(ledger, members, paths):
    """members and paths come from rp_pages.resolve()."""
    # A shallow clone knows only the newest commit, so git would date every page
    # to it. That is how the weekly job kept resetting these; keep what is there.
    shallow = _git('rev-parse', '--is-shallow-repository') == 'true'
    known = current_lastmods() if shallow else {}

    urls = []
    seen = set()

    def add(url_path, lastmod):
        if url_path in seen:
            return
        f = path_to_file(url_path)
        if not f.exists() or is_noindex(f):
            return
        seen.add(url_path)
        urls.append((url_path, lastmod))

    for p in STATIC_PAGES:
        f = path_to_file(p)
        if f.exists():
            add(p, known.get(p) or git_lastmod(f.relative_to(ROOT).as_posix()))

    # Generated pages: lastmod comes from the ledger's content_sha tracking, so a
    # protocol only claims to have changed when its rendered content really did.
    changed = {}
    for i, (path, _, _, pid) in paths.items():
        changed[i] = ledger[pid].get('last_changed') or date.today().isoformat()
        add(path, changed[i])

    # Hub pages: newest change among their members. The live topics, not the
    # ledger's pinned ones: a hub made by merging topics has no pinned rows of its
    # own, so /protocols/mcl-sprain/ and /protocols/tfcc-surgery/ were left out.
    for topic, idxs in sorted(members.items()):
        add(f'/protocols/{topic}/', max(changed[i] for i in idxs))

    urls.sort(key=lambda u: u[0])
    lines = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for url_path, lastmod in urls:
        lines.append('  <url>')
        lines.append(f'    <loc>{xml_escape(SITE + url_path)}</loc>')
        lines.append(f'    <lastmod>{xml_escape(lastmod)}</lastmod>')
        lines.append('  </url>')
    lines.append('</urlset>')

    write_text(SITEMAP_PATH, '\n'.join(lines) + '\n')
    print(f'  Generated sitemap.xml — {len(urls)} URLs')
    return len(urls)
