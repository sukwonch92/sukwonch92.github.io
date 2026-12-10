import re
import datetime
import html
import unicodedata
import os
import time
from pathlib import Path
from urllib.parse import quote
from email.utils import parsedate_to_datetime

import requests
from bs4 import BeautifulSoup

# Configuration
EMAIL = 'sukwonchoi@unomaha.edu'
SCHOLAR_ID = 'y6YQ1ekAAAAJ'
MAX_ATTEMPTS = 5
REQUEST_INTERVAL = 1.0

P = Path('index.html')
source = P.read_text(encoding='utf-8')

match = re.search(
    r'<section id="publications">.*?</section>',
    source,
    re.S
)

if not match:
    raise RuntimeError('Publication section missing')

soup = BeautifulSoup(match.group(), 'html.parser')
section = soup.section

session = requests.Session()
session.headers['User-Agent'] = (
    f'SukwonChoiWebsite/2.0 (mailto:{EMAIL})'
)

last_request = 0.0
failures = 0
added = 0
updated = 0


def norm(s):
    return ''.join(
        c for c in unicodedata.normalize(
            'NFKC', s
        ).casefold()
        if c.isalnum()
    )


def retry_delay(response, attempt):
    delay = 2 ** (attempt + 1)

    if response is not None:
        value = response.headers.get('Retry-After')

        if value:
            try:
                delay = max(delay, float(value))
            except ValueError:
                try:
                    target = parsedate_to_datetime(value)
                    now = datetime.datetime.now(
                        datetime.timezone.utc
                    )
                    delay = max(
                        delay,
                        (target - now).total_seconds()
                    )
                except (ValueError, TypeError):
                    pass

    return delay


def get(url, **params):
    global last_request

    params.setdefault('mailto', EMAIL)

    for attempt in range(MAX_ATTEMPTS):

        elapsed = time.monotonic() - last_request

        if elapsed < REQUEST_INTERVAL:
            time.sleep(REQUEST_INTERVAL - elapsed)

        response = None

        try:
            last_request = time.monotonic()

            response = session.get(
                url,
                params=params,
                timeout=30
            )

            response.raise_for_status()
            return response

        except requests.RequestException as ex:

            status = (
                response.status_code
                if response is not None
                else None
            )

            retryable = (
                status in (429, 500, 502, 503, 504)
                or isinstance(
                    ex,
                    (requests.Timeout,
                     requests.ConnectionError)
                )
            )

            if not retryable or attempt == MAX_ATTEMPTS - 1:
                raise

            delay = retry_delay(response, attempt)

            print(
                f'Crossref HTTP {status}: '
                f'retrying in {delay:.1f}s '
                f'({attempt + 1}/{MAX_ATTEMPTS - 1})'
            )

            time.sleep(delay)


def title(w):
    return (w.get('title') or [''])[0]


def own(a):
    return (
        norm(a.get('family', '')) == 'choi'
        and norm(a.get('given', '')) in ('sukwon', 's')
    )


def lookup(t):
    items = get(
        'https://api.crossref.org/works',
        **{
            'query.bibliographic': t,
            'rows': 5
        }
    ).json()['message']['items']

    candidates = [
        w for w in items
        if norm(title(w)) == norm(t)
        and any(own(a) for a in w.get('author', []))
        and w.get('type') in (
            'journal-article',
            'proceedings-article'
        )
    ]

    return candidates[0] if len(candidates) == 1 else None


def year(w):
    for k in (
        'published-print',
        'published',
        'published-online',
        'issued'
    ):
        dates = w.get(k, {}).get('date-parts')

        if dates and dates[0]:
            return str(dates[0][0])

    return ''


def details(w):
    v = w.get('volume', '')
    i = w.get('issue', '')
    p = w.get('page') or w.get('article-number', '')

    volume = str(v)

    if i:
        volume += f'({i})'

    return ', '.join(
        x for x in (volume, str(p)) if x
    )


def update(entry, w):
    body = entry.find('div')

    if not body:
        return

    strong = body.find('strong')
    em = body.find('em')
    y = entry.select_one('.year')

    if not all((strong, em, y)):
        return

    if not strong.find('a') and w.get('DOI'):
        a = soup.new_tag(
            'a',
            href='https://doi.org/' + w['DOI'],
            target='_blank',
            rel='noopener'
        )

        a.string = strong.get_text()
        strong.clear()
        strong.append(a)

    if year(w):
        y.string = year(w)

    old = body.select_one('.crossref-details')
    d = details(w)

    if d:
        if not old:
            old = soup.new_tag(
                'span',
                attrs={'class': 'crossref-details'}
            )
            em.insert_after(old)

        old.string = ', ' + d

    # Remove In Press only when final bibliographic
    # information is available.
    final_publication = (
        w.get('type') == 'journal-article'
        and w.get('volume')
        and (w.get('page') or w.get('article-number'))
    ) or (
        w.get('type') == 'proceedings-article'
        and w.get('DOI')
        and w.get('page')
        and year(w)
    )

    if final_publication:
        for node in list(body.find_all(string=True)):
            if node.find_parent(['strong', 'a']):
                continue

            original = str(node)

            revised = re.sub(
                r'\s*\(\s*in press\s*\)',
                '',
                original,
                flags=re.I
            )

            if revised != original:
                node.replace_with(revised)


def authors(w):
    out = []

    for a in w.get('author', []):
        family = a.get('family', '')
        given = a.get('given', '')

        initials = ' '.join(
            x[0].upper() + '.'
            for x in re.findall(r'[^\W\d_]+', given)
            if x
        )

        name = html.escape(
            family + (', ' + initials if initials else '')
        )

        if own(a):
            name = (
                '<u style="text-underline-offset: 3px; '
                'text-decoration-thickness: 1px;">'
                '<strong style="font-weight:700">'
                'Choi, S.</strong></u>'
            )

        out.append(name)

    if not out:
        return ''

    if len(out) == 1:
        return out[0]

    return ', '.join(out[:-1]) + (
        ', &amp; ' if len(out) > 2 else ' &amp; '
    ) + out[-1]


before = str(section)
metrics_snapshot = None
known = set()
dois = set()

entries = section.select('.entry')

# Collect existing titles and DOIs before updating.
for e in entries:
    strong = e.find('strong')

    if not strong:
        continue

    known.add(norm(strong.get_text()))

    a = strong.find('a', href=True)

    if a and 'doi.org/' in a['href']:
        doi = a['href'].split('doi.org/', 1)[1]
        dois.add(doi.lower())

print(f'Existing publications: {len(entries)}')

# Update existing publication records.
for e in entries:
    strong = e.find('strong')

    if not strong:
        continue

    t = strong.get_text()
    a = strong.find('a', href=True)

    try:
        w = None

        if a and 'doi.org/' in a['href']:
            doi = a['href'].split('doi.org/', 1)[1]

            w = get(
                'https://api.crossref.org/works/'
                + quote(doi, safe='/')
            ).json()['message']

        else:
            w = lookup(t)

        if (
            w
            and norm(title(w)) == norm(t)
            and any(
                own(a) for a in w.get('author', [])
            )
        ):
            previous = str(e)
            update(e, w)

            if w.get('DOI'):
                dois.add(w['DOI'].lower())

            if str(e) != previous:
                updated += 1
                print('Updated:', t)

    except (
        requests.RequestException,
        ValueError,
        KeyError
    ) as ex:
        failures += 1
        print('Existing record preserved:', t, ex)


# Discover new publications through SerpApi.
try:
    key = os.environ.get('SERPAPI_KEY')

    if not key:
        raise ValueError('SERPAPI_KEY is missing')

    for start in range(0, 1000, 100):

        response = session.get(
            'https://serpapi.com/search.json',
            params={
                'engine': 'google_scholar_author',
                'author_id': SCHOLAR_ID,
                'hl': 'en',
                'start': start,
                'num': 100,
                'api_key': key
            },
            timeout=30
        )

        if response.status_code != 200:
            raise ValueError(
                f'SerpAPI HTTP {response.status_code}'
            )

        data = response.json()

        if data.get('error'):
            raise ValueError('SerpAPI returned an error')

        if start == 0:
            metrics = {}
            for item in data.get('cited_by', {}).get('table', []):
                for name in ('citations', 'h_index'):
                    value = item.get(name, {}).get('all')
                    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                        metrics[name] = value
            if set(metrics) == {'citations', 'h_index'}:
                metrics_snapshot = metrics

        rows = data.get('articles', [])

        print(
            f'SerpAPI returned {len(rows)} '
            f'articles at offset {start}'
        )

        if not rows:
            break

        for row in rows:
            t = row.get('title', '')

            if not t or norm(t) in known:
                continue

            try:
                w = lookup(t)

            except (
                requests.RequestException,
                ValueError,
                KeyError
            ) as ex:
                failures += 1
                print('Lookup skipped:', t, ex)
                continue

            if (
                not w
                or not w.get('DOI')
                or w['DOI'].lower() in dois
                or norm(title(w)) in known
                or not year(w)
                or not w.get('container-title')
            ):
                continue

            venue = html.escape(w['container-title'][0])
            doi = html.escape(w['DOI'], quote=True)

            category = (
                'Journal'
                if w['type'] == 'journal-article'
                else 'Conference'
            )

            heading = next(
                (
                    h for h in section.find_all('h3')
                    if category in h.get_text()
                ),
                None
            )

            if not heading:
                failures += 1
                print('Missing heading:', category)
                continue

            fragment = BeautifulSoup(
                f'<div class="entry">'
                f'<span class="year">{year(w)}</span>'
                f'<div><strong>'
                f'<a href="https://doi.org/{doi}" '
                f'target="_blank" rel="noopener">'
                f'{html.escape(title(w))}</a>'
                f'</strong><br/>{authors(w)}<br/>'
                f'<em>{venue}</em></div></div>',
                'html.parser'
            ).div

            heading.insert_after(fragment)
            update(fragment, w)

            known.add(norm(t))
            known.add(norm(title(w)))
            dois.add(w['DOI'].lower())

            added += 1
            print('New publication:', title(w))

        if len(rows) < 100:
            break

except (
    requests.RequestException,
    ValueError,
    KeyError
) as ex:
    failures += 1
    print('Scholar unavailable:', type(ex).__name__)


# Save only when publication information has changed.
if str(section) != before:

    result = (
        source[:match.start()]
        + str(section)
        + source[match.end():]
    )

    result = re.sub(
        r'Last Updated: [A-Za-z]+ \d{4}',
        'Last Updated: '
        + datetime.date.today().strftime('%B %Y'),
        result,
        count=1
    )

    P.write_text(result, encoding='utf-8')
    print('Updated publications')

else:
    print('No changes')


# Update Scholar metrics independently of publication changes.
if metrics_snapshot is not None:
    from zoneinfo import ZoneInfo
    current = P.read_text(encoding='utf-8')
    values = {
        'scholar-citations': str(metrics_snapshot['citations']),
        'scholar-h-index': str(metrics_snapshot['h_index']),
        'scholar-as-of': datetime.datetime.now(ZoneInfo('America/Chicago')).strftime('%B %Y')
    }
    revised = current
    for ident, value in values.items():
        pattern = r'(<span\b[^>]*\bid="' + re.escape(ident) + r'"[^>]*>)[^<]*(</span>)'
        revised, count = re.subn(pattern, lambda m: m.group(1) + value + m.group(2), revised, count=1)
        if count != 1:
            raise RuntimeError('Missing Scholar metric field: ' + ident)
    if revised != current:
        P.write_text(revised, encoding='utf-8')
        print('Updated Scholar metrics')
    print(f"Scholar citations: {metrics_snapshot['citations']}")
    print(f"Scholar h-index: {metrics_snapshot['h_index']}")
    print('Scholar as of: ' + values['scholar-as-of'])
else:
    print('Scholar metrics unavailable; previous values preserved')

print('----- UPDATE SUMMARY -----')
print(f'Existing publications: {len(entries)}')
print(f'Updated publications: {updated}')
print(f'New publications: {added}')
print(f'Lookup failures: {failures}')
print('--------------------------')
