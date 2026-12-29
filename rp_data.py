"""Shared CSV loading, validation, and field-derivation for the protocol pipeline.

Extracted from generate-protocols.py so the page/slug/sitemap generators can
reuse the exact same derivations. The protocol record shape produced by
build_protocols() is what ends up in protocols.js, so changing it changes the
site's client-side data — do that deliberately.

Module name note: never name a module or top-level directory after an importable
package. This repo already shadows `requests` via requests/index.html (see
CLAUDE.md), so everything here takes the rp_ prefix.
"""

import csv
import re
import sys
from collections import Counter
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CSV_PATH = ROOT / 'protocols-import.csv'

EXPECTED_COLUMNS = {
    'Body Region', 'Body Region Display', 'Surgery Category', 'Surgery Type',
    'Source Organization', 'Surgeon(s) / Author(s)', 'Protocol URL',
    'Publication Date', 'Cataloged Date', 'WB Status', 'Key Restrictions',
    'Timeline / Phases', 'Notes',
}

LANDING_PAGES = {
    'Shoulder':   ROOT / 'shoulder'   / 'index.html',
    'Knee':       ROOT / 'knee'       / 'index.html',
    'Hip':        ROOT / 'hip'        / 'index.html',
    'Spine':      ROOT / 'spine'      / 'index.html',
    'Ankle/Foot': ROOT / 'ankle-foot' / 'index.html',
    'Elbow':      ROOT / 'elbow'      / 'index.html',
    'Wrist/Hand': ROOT / 'wrist-hand' / 'index.html',
}

# Region -> URL path for the landing page, used for internal links and JSON-LD.
REGION_PATHS = {
    'Shoulder':   '/shoulder/',
    'Knee':       '/knee/',
    'Hip':        '/hip/',
    'Spine':      '/spine/',
    'Ankle/Foot': '/ankle-foot/',
    'Elbow':      '/elbow/',
    'Wrist/Hand': '/wrist-hand/',
}

# Regions intentionally without a landing page — reachable via the homepage
# 'Other' category button. A region in neither list gets a warning.
NO_LANDING_PAGE = {'Leg', 'Multiple', 'Head'}


def setup_console():
    """Make stdout UTF-8 safe.

    Warnings print Surgery Types containing em-dashes. On a cp1252 console that
    raises UnicodeEncodeError *after* files are written — the worst failure mode
    available here, since it aborts mid-run with the repo half-updated.
    """
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    if hasattr(sys.stderr, 'reconfigure'):
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')


def normalize(value):
    return (value or '').strip()


# Bookkeeping text meaning "the source document doesn't say" — not a value.
# Deliberately scoped to the two attribution columns: 'N/A' in WB Status is real
# clinical content on 80 upper-extremity rows and must survive untouched.
PLACEHOLDER_COLUMNS = ('Surgeon(s) / Author(s)', 'Publication Date')

# The trailing group covers the qualified forms the CSV actually carries —
# 'Not listed (system-level guideline)', '(multi-surgeon practice)'. The
# parenthetical explains the absence; it is not an author.
_PLACEHOLDER_RE = re.compile(
    r'^(not listed|not specified|not stated|not provided|unknown|none|n/?a)'
    r'(\s*\([^)]*\))?$',
    re.IGNORECASE)


def field(record, column):
    """Read a CSV column, collapsing attribution placeholders to ''.

    An empty cell and the string 'Not listed' say the same thing, but only the
    blank was treated as absent — so 'Not listed' shipped as a rendered
    "Published" row, a byline suffix, and a schema.org Person named "Not
    listed". Callers already skip '', so normalizing here fixes every surface at
    once.
    """
    value = normalize(record.get(column))
    if column in PLACEHOLDER_COLUMNS and _PLACEHOLDER_RE.match(value):
        return ''
    return value


def wrong_column_count(record):
    """True when a DictReader row had more or fewer fields than the header.

    csv does not complain about either. Extra fields land under the key None and
    missing ones read as None, so one unquoted comma shifts every later column:
    an iliopsoas protocol was live with half its weight-bearing text under Key
    Restrictions and its restrictions under Timeline and Notes. No summary field
    looks wrong on its own when that happens, so the count is the only signal.
    """
    return None in record or any(v is None for v in record.values())


def load_records(path=CSV_PATH):
    if not path.exists():
        raise SystemExit(f'Missing file: {path}')
    with path.open(newline='', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        fieldnames = list(reader.fieldnames or [])
        records = list(reader)
    if not records:
        raise SystemExit('CSV file contains no data rows.')
    return records, fieldnames


# ── Validation ────────────────────────────────────────────────────────────────

def validate(records, fieldnames):
    """Return (errors, warnings).

    (Protocol URL, Surgery Type) is the primary key the slug ledger is built on,
    so its uniqueness is a hard error checked against *every* prior row. The
    previous implementation stored only the first row's surgery type per URL, so
    the sequence X/T1, X/T2, X/T2 compared row 3 against T1, failed to match, and
    passed as a warning — letting a true duplicate through into the ledger.
    """
    errors = []
    warnings = []

    missing_cols = EXPECTED_COLUMNS - set(fieldnames)
    if missing_cols:
        errors.append(f"CSV is missing expected columns: {', '.join(sorted(missing_cols))}")

    seen_pairs = {}   # (url, surgery_type) -> first row   — hard uniqueness
    seen_urls = {}    # url -> first row                   — shared-PDF warning

    for i, record in enumerate(records, start=2):
        row = f'Row {i}'
        if wrong_column_count(record):
            errors.append(
                f'{row}: Wrong number of columns, so its fields are in the wrong '
                f'places. Wrap any field containing a comma in double quotes, and '
                f'write a quote inside it as "" (not \\")'
            )
            continue
        url = normalize(record.get('Protocol URL'))
        surgery_type = normalize(record.get('Surgery Type'))

        if not url:
            errors.append(f'{row}: Missing Protocol URL')
        else:
            if not url.startswith(('http://', 'https://')):
                errors.append(f"{row}: URL does not start with http:// or https:// — '{url[:80]}'")

            pair = (url, surgery_type)
            if pair in seen_pairs:
                errors.append(
                    f'{row}: Duplicate protocol — same URL and Surgery Type as '
                    f"row {seen_pairs[pair]} — '{url[:80]}'"
                )
            else:
                seen_pairs[pair] = i
                # Same URL, different Surgery Type = one PDF covering multiple
                # approaches. Intentional; CLAUDE.md documents MGH ACL and Lahey THA.
                if url in seen_urls:
                    warnings.append(
                        f'{row}: Shares URL with row {seen_urls[url]} but different '
                        f'Surgery Type — verify this is intentional (one PDF, multiple approaches)'
                    )
                else:
                    seen_urls[url] = i

        surgery_category = normalize(record.get('Surgery Category'))
        if not surgery_category and not surgery_type:
            warnings.append(
                f"{row}: Missing both Surgery Category and Surgery Type — "
                f"protocol name will be 'Untitled Protocol'"
            )

        if not normalize(record.get('Source Organization')):
            warnings.append(f'{row}: Missing Source Organization')

        if not normalize(record.get('Body Region Display')) and not normalize(record.get('Body Region')):
            warnings.append(
                f"{row}: Missing Body Region and Body Region Display — "
                f"protocol will appear under 'Other'"
            )

    return errors, warnings


# ── Field derivation ──────────────────────────────────────────────────────────

def infer_type(record):
    surgery_type = (record.get('Surgery Type') or '').lower()
    surgery_category = (record.get('Surgery Category') or '').lower()
    if any(k in surgery_type for k in ['non-op', 'non op', 'nonoperative', 'non-operative']) or \
       any(k in surgery_category for k in ['non-op', 'non op', 'nonoperative', 'non-operative']):
        return 'nonop'
    if any(k in surgery_type for k in ['educat', 'patient', 'home']) or \
       any(k in surgery_category for k in ['educat', 'patient', 'home']):
        return 'education'
    return 'postop'


def dedupe_name(category, surgery_type):
    """Strip a redundant category prefix off the surgery type.

    'ACL Reconstruction' + 'ACL Reconstruction — BPTB Autograft' -> 'BPTB Autograft'
    Also used to build the protocol-page slug so URLs don't stutter.
    """
    if not surgery_type or not category:
        return surgery_type
    if surgery_type.lower().startswith(category.lower()):
        remainder = surgery_type[len(category):].strip().lstrip('—–- :').strip()
        return remainder if remainder else None
    return surgery_type


# ── Weight-bearing badge ──────────────────────────────────────────────────────

# An arm protocol's "FWB" means the patient may walk, or lean on the arm, and the
# text rarely says which. A one-word badge can't carry that, so there is none.
NO_WB_BADGE_REGIONS = {'Shoulder', 'Elbow', 'Wrist/Hand'}

_WB = r'(?:WB|weight[-\s]?bearing)'
_PERCENT = r'\b\d{1,2}(?:\s*(?:-|–|to)\s*\d{1,3})?\s*%'

# Every way the CSV states a status, one group per badge. Whole words only: a
# substring search reads "TTWB" as nothing and "FFWB" (flat-foot) as "FWB".
_WB_STATUS_RE = re.compile(rf"""
    (?P<skip>  \bavoid(?:ing)?\s+toe[-\s]touch\b      # a warning, not the status
             | \bNWB\s+ROM\b )                         # a motion exercise
  | (?P<NWB>   \bNWB\b | \bnon[-\s]?{_WB}\b )
  | (?P<TDWB>  \b(?:TDWB|TTWB|TWB)\b | \b(?:touch[-\s]?down|toe[-\s]touch|heel[-\s]touch)\b )
  | (?P<PWB>   \bPWB(?:AT)?\b | \bFFWB\b | \b(?:flat[-\s]foot|foot[-\s]flat)\b
             | \bpartial\s+(?:progressive\s+)?(?:\(\d+%\)\s*)?{_WB}\b
             | {_PERCENT}\s*(?:{_WB}|BW|PWB|FFWB|body\s?weight|flat[-\s]foot)\b
             | \b\d+\s*lbs?\s+(?:{_WB}|PWB|FFWB)\b )
  | (?P<WBAT>  \bWBAT\b | \b{_WB}\s+(?:as\s+tolerated|to\s+tolerance)\b )
  | (?P<unstated>  \b(?:modified|protected|progressive)\s+{_WB}\b
             | (?<!full\s)\bWB\s+in\s+locked\s+brace\b
             | \bFWB\s+independent\s+of\s+crutches\s+when\b )   # a milestone
  | (?P<FWB>   \bFWB(?:AT)?\b | \b(?:full|100%)\s+{_WB}\b )
""", re.IGNORECASE | re.VERBOSE)

# Wording that puts the choice of status on something the badge can't show.
_WB_VARIES_RE = re.compile(
    r'\bper graft type\b|\b(?:by|per) (?:procedure|tear type)\b|\bvaries by\b|^either\b',
    re.IGNORECASE)
_WB_CHOICE_RE = re.compile(
    r'\bdepend(?:s|ing) on\b|,\s*or\s+(?:NWB|TDWB|TTWB|PWB|WBAT|FWB)\b', re.IGNORECASE)

# A clause about one group of patients: "Root repair: NWB x 4 wks",
# "WBAT (Grade 2)", "TTWB x6 weeks if concurrent PLC or LCL repair".
_WB_GROUP_RE = re.compile(r"""
    ^(?!\s*(?:wks?|weeks?|days?|phase)\b)[^:]{2,60}:\s
  | \b(?:allograft|autograft|osteotomy|TTO|microfracture|concurrent|OATS|ACI|Dr\.)(?!\s+healing)
  | \b(?:opening|closing)[-\s]wedge\b | \b(?:FC|PF|TF|PTG)\s+lesions?\b | \bgrade\s+[IV\d] | \brepair\s+types?\b
""", re.IGNORECASE | re.VERBOSE)


def _wb_statuses(text):
    return [m for m in _WB_STATUS_RE.finditer(text) if m.lastgroup != 'skip']


def extract_wb_initial(wb_text, region=''):
    """The starting weight-bearing status, for the card badge and the WB filter.

    One of NWB, TDWB, PWB, WBAT, FWB, or '' for no badge. A missing badge sends
    the reader to the full text; a wrong one can tell a clinician to load a joint
    the surgeon wants protected. So this returns '' whenever the text doesn't
    settle on one starting status: arm protocols, vague terms ("modified WB"), a
    different start for some patients (graft, procedure, grade, surgeon), or a
    source that contradicts itself.

    rp_verify.py checks this against real rows. Add yours there when changing it.
    """
    text = normalize(wb_text)
    if not text or region in NO_WB_BADGE_REGIONS:
        return ''
    found = _wb_statuses(text)
    if not found or found[0].lastgroup == 'unstated':
        return ''
    start = found[0].lastgroup

    varies = _WB_VARIES_RE.search(text)
    if (varies and varies.start() < found[0].start()) or _WB_CHOICE_RE.search(text):
        return ''

    # Split on ';' and sentence ends; look inside brackets separately as well,
    # for "50% WB first 2 wks (non-WB if microfracture noted)".
    clauses = re.split(r';|(?<!Dr)\.\s', text)
    clauses += re.findall(r'\(([^)]*)\)', text)
    for clause in clauses:
        in_clause = _wb_statuses(clause)
        if not in_clause or in_clause[0].lastgroup in (start, 'unstated'):
            continue
        before, after = clause[:in_clause[0].start()], clause[in_clause[0].end():]
        # A second status that also starts at week 0 contradicts the first.
        if re.match(r'\s+(?:wks?|weeks?)\s+0\b', after, re.IGNORECASE):
            return ''
        # "exception: WBAT at 1-2 wks for..." is a later step, not a start.
        if (re.match(r'\s+(?:at|by|after|wks?|weeks?)\s+\d', after, re.IGNORECASE)
                or re.search(r'\b(?:wks?|weeks?)\s+\d', before, re.IGNORECASE)):
            continue
        if _WB_GROUP_RE.search(clause):
            return ''
    return start


_MONTHS = {
    'jan': 1, 'feb': 2, 'mar': 3, 'apr': 4, 'may': 5, 'jun': 6,
    'jul': 7, 'aug': 8, 'sep': 9, 'oct': 10, 'nov': 11, 'dec': 12,
}

_MONTH_ALT = '|'.join(_MONTHS)

# Alternatives are ordered longest-first so that at a given start position the
# fullest form wins: '2024-07-26' must not be consumed as '2024-07' or '2024'.
_PUB_DATE_RE = re.compile(rf"""
    (?P<ymd_y>\b(?:19|20)\d{{2}})-(?P<ymd_m>0[1-9]|1[0-2])-(?P<ymd_d>0[1-9]|[12]\d|3[01])\b
  | (?P<ym_y>\b(?:19|20)\d{{2}})-(?P<ym_m>0[1-9]|1[0-2])\b
  | (?P<mdy_m>{_MONTH_ALT})[a-z]*\.?\s+(?P<mdy_d>\d{{1,2}}),\s*(?P<mdy_y>(?:19|20)\d{{2}})\b
  | (?P<my_m>{_MONTH_ALT})[a-z]*\.?\s+(?P<my_y>(?:19|20)\d{{2}})\b
  | \b(?P<sdy_m>0?[1-9]|1[0-2])/(?P<sdy_d>0?[1-9]|[12]\d|3[01])/(?P<sdy_y>(?:19|20)\d{{2}})\b
  | \b(?P<sy_m>0?[1-9]|1[0-2])/(?P<sy_y>(?:19|20)\d{{2}})\b
  | (?P<y>\b(?:19|20)\d{{2}}\b)
""", re.IGNORECASE | re.VERBOSE)


def parse_pub_date(text):
    """Parse a free-text Publication Date into an ISO-8601 date, or None.

    schema.org datePublished must be a Date. 341 of 887 CSV rows carry no usable
    date (197 blank, 144 the literal string 'Not listed'), so those rows have to
    omit the key entirely — emitting "datePublished":"Not listed" is exactly what
    Search Console flags as invalid structured data.

    Takes the *leftmost* date in the string, which is the publication date in
    every multi-date form present in the CSV:
        'Approved March 2019; Review Date March 2022' -> '2019-03'
        '2020 (updated from August 2019)'             -> '2020'
        'Revised April 2021 (original April 2019)'    -> '2021-04'

    Precision is preserved rather than padded: a year-only source stays '2015'
    and never becomes '2015-01-01', because ISO 8601 reduced precision is valid
    here and inventing a month would assert a fact the source does not support.
    """
    match = _PUB_DATE_RE.search(text or '')
    if not match:
        return None
    g = match.groupdict()

    if g['ymd_y']:
        y, m, d = int(g['ymd_y']), int(g['ymd_m']), int(g['ymd_d'])
    elif g['ym_y']:
        return f"{int(g['ym_y']):04d}-{int(g['ym_m']):02d}"
    elif g['mdy_y']:
        y, m, d = int(g['mdy_y']), _MONTHS[g['mdy_m'][:3].lower()], int(g['mdy_d'])
    elif g['my_y']:
        return f"{int(g['my_y']):04d}-{_MONTHS[g['my_m'][:3].lower()]:02d}"
    elif g['sdy_y']:
        y, m, d = int(g['sdy_y']), int(g['sdy_m']), int(g['sdy_d'])
    elif g['sy_y']:
        return f"{int(g['sy_y']):04d}-{int(g['sy_m']):02d}"
    else:
        return g['y']

    # The regex bounds day to 01-31, which still admits 2021-02-30. Drop to
    # month precision rather than emit a date that does not exist.
    try:
        date(y, m, d)
    except ValueError:
        return f'{y:04d}-{m:02d}'
    return f'{y:04d}-{m:02d}-{d:02d}'


def classify_source(url, source_org):
    url_lower = (url or '').lower()
    org_lower = (source_org or '').lower()
    if '.edu' in url_lower or any(x in org_lower for x in ['university', 'college']):
        return 'academic'
    if any(x in org_lower for x in ['hospital', 'medical center', 'health system', 'health']):
        return 'hospital'
    if any(x in org_lower for x in [' md', ' do', 'dr. ', 'dr ']):
        return 'surgeon'
    return 'clinic'


_NONOP_SUFFIX = re.compile(r'\s*(?:[—–-]\s*)?\(?non-?operative\)?(?=\s|$)', re.IGNORECASE)


def _strip_nonop_suffix(category, cleaned_type):
    """Drop a redundant 'Non-Operative' from the type when it is also the category.

    38 rows carried the label in both places, rendering as
    'Non-Operative — Cervical Radiculopathy (Non-Operative)'. Display only:
    slugs come from dedupe_name(), so URLs are untouched.
    """
    if not cleaned_type or (category or '').lower() != 'non-operative':
        return cleaned_type
    stripped = _NONOP_SUFFIX.sub('', cleaned_type)
    stripped = re.sub(r'\s{2,}', ' ', stripped).strip().strip('—–- ').strip()
    return stripped or cleaned_type


def protocol_name(record):
    surgery_category = normalize(record.get('Surgery Category'))
    surgery_type = normalize(record.get('Surgery Type'))
    cleaned_type = _strip_nonop_suffix(surgery_category, dedupe_name(surgery_category, surgery_type))
    if surgery_category and cleaned_type:
        # Category-first reads well for surgeries ("ACL Reconstruction — BPTB
        # Autograft") but not for the catch-all Non-Operative category, where
        # the condition is the headline: "Cervical Radiculopathy — Non-Operative".
        if surgery_category.lower() == 'non-operative':
            return f'{cleaned_type} — {surgery_category}'
        return f'{surgery_category} — {cleaned_type}'
    return surgery_category or surgery_type or 'Untitled Protocol'


def build_protocols(records, paths=None, cpg=None, variants=None, tags=None):
    """Build the record list that becomes protocols.js.

    Field order and content must stay stable — protocols.js is consumed by
    index.html's search/filter/modal code.

    paths: optional {row_index: (url_path, ...)} adding a 'path' field so homepage
    cards can link to each protocol's own page. Sourced from the same slug
    resolution the static pages use, so the two cannot disagree.

    cpg: optional {row_index: guideline_url} from rp_cpg.resolve adding a 'cpg'
    field, which the Treatment Planner uses to offer the paired clinical
    practice guideline. Only rows listed in cpg_pairings.csv carry one.

    variants: optional {row_index: {'label', 'options'}} from rp_variants.resolve
    adding a 'variant' field for protocols whose precautions branch on a choice
    (surgical approach, graft type). Only rows in protocol-variants.csv carry one.

    tags: optional {row_index: ['popular', ...]} from rp_signals.resolve, the
    usage and freshness badges shown on cards and used by the Highlights filter.
    """
    protocols = []
    for i, record in enumerate(records):
        url = normalize(record.get('Protocol URL'))
        category = (normalize(record.get('Body Region Display'))
                    or normalize(record.get('Body Region')) or 'Other')
        source_org = normalize(record.get('Source Organization'))
        wb_status = normalize(record.get('WB Status'))

        entry = {
            'url': url,
            'category': category,
            'name': protocol_name(record),
            'type': infer_type(record),
            'sourceOrganization': source_org,
            'sourceType': classify_source(url, source_org),
            'surgeons': normalize(record.get('Surgeon(s) / Author(s)')),
            'publicationDate': normalize(record.get('Publication Date')),
            'wbStatus': wb_status,
            'wbInitial': extract_wb_initial(wb_status, category),
            'keyRestrictions': normalize(record.get('Key Restrictions')),
            'timelinePhases': normalize(record.get('Timeline / Phases')),
            'notes': normalize(record.get('Notes')),
            'isPdf': url.lower().split('?')[0].endswith('.pdf'),
        }
        if paths and i in paths:
            entry['path'] = paths[i][0]
        if cpg and i in cpg:
            entry['cpg'] = cpg[i]
        if variants and i in variants:
            entry['variant'] = variants[i]
        if tags and i in tags:
            entry['tags'] = tags[i]
        protocols.append(entry)
    return protocols


def region_counts(protocols):
    return Counter(p['category'] for p in protocols)


# ── HTML patching ─────────────────────────────────────────────────────────────

def sync_count(path, pattern, replacement, label):
    """Patch a count in an HTML file; warn loudly if the pattern stops matching."""
    html = path.read_text(encoding='utf-8')
    updated, n = re.subn(pattern, replacement, html)
    if n == 0:
        print(f'  WARNING: {label}: pattern matched nothing in {path.relative_to(ROOT)} — count NOT synced')
    elif updated != html:
        write_text(path, updated)
        print(f'  Updated {label} in {path.relative_to(ROOT)}')


SENTINEL = '<!-- RP:{name}:START -->'
SENTINEL_END = '<!-- RP:{name}:END -->'


def splice(path, name, payload, label=None):
    """Replace content between <!-- RP:NAME:START --> and <!-- RP:NAME:END -->.

    Uses a callable replacement because re.sub interprets backslash escapes
    (\\g<1>, \\1, \\\\) inside *string* replacements — generated HTML containing a
    backslash would silently corrupt the page. sync_count() above is safe only
    because its replacements are literal digits.

    Returns True if the file changed.
    """
    label = label or name
    start = SENTINEL.format(name=name)
    end = SENTINEL_END.format(name=name)
    html = path.read_text(encoding='utf-8')

    pattern = re.compile(
        f'({re.escape(start)})(.*?)({re.escape(end)})',
        re.DOTALL,
    )
    if not pattern.search(html):
        print(f'  WARNING: sentinel {name} not found in {path.relative_to(ROOT)} — NOT spliced')
        return False

    updated = pattern.sub(lambda m: m.group(1) + payload + m.group(3), html)
    if updated != html:
        write_text(path, updated)
        print(f'  Spliced {label} into {path.relative_to(ROOT)}')
        return True
    return False


def write_text(path, text):
    """Write UTF-8 with LF endings, creating parents. Idempotent: skips no-op writes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        try:
            if path.read_text(encoding='utf-8') == text:
                return False
        except UnicodeDecodeError:
            pass
    with path.open('w', encoding='utf-8', newline='\n') as f:
        f.write(text)
    return True
