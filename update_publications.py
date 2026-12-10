import re, datetime, html, unicodedata, os
from pathlib import Path
import requests
from bs4 import BeautifulSoup
from urllib.parse import quote

P=Path('index.html')
source=P.read_text(encoding='utf-8')
match=re.search(r'<section id="publications">.*?</section>',source,re.S)
if not match: raise RuntimeError('Publication section missing')
soup=BeautifulSoup(match.group(),'html.parser')
section=soup.section
session=requests.Session()
session.headers['User-Agent']='SukwonChoiWebsite/1.0 (mailto:sukwonchoi@unomaha.edu)'
def norm(s): return ''.join(c for c in unicodedata.normalize('NFKC',s).casefold() if c.isalnum())
def get(url,**params):
 r=session.get(url,params=params,timeout=30); r.raise_for_status(); return r

def title(w): return (w.get('title') or [''])[0]
def own(a): return norm(a.get('family',''))=='choi' and norm(a.get('given','')) in ('sukwon','s')
def lookup(t):
 items=get('https://api.crossref.org/works', **{'query.bibliographic':t,'rows':5,'mailto':'sukwonchoi@unomaha.edu'}).json()['message']['items']
 candidates=[w for w in items if norm(title(w))==norm(t) and any(own(a) for a in w.get('author',[])) and w.get('type') in ('journal-article','proceedings-article')]
 return candidates[0] if len(candidates)==1 else None

def year(w):
 for k in ('published-print','published','published-online','issued'):
  if w.get(k,{}).get('date-parts'): return str(w[k]['date-parts'][0][0])
 return ''
def details(w):
 v=w.get('volume',''); i=w.get('issue',''); p=w.get('page') or w.get('article-number','')
 return ', '.join(x for x in (str(v)+(f'({i})' if i else ''),str(p)) if x)
def update(entry,w):
 body=entry.find('div'); strong=body.find('strong'); em=body.find('em'); y=entry.select_one('.year')
 if not all((strong,em,y)): return
 if not strong.find('a') and w.get('DOI'):
  a=soup.new_tag('a',href='https://doi.org/'+w['DOI'],target='_blank',rel='noopener'); a.string=strong.get_text(); strong.clear(); strong.append(a)
 if year(w): y.string=year(w)
 old=body.select_one('.crossref-details'); d=details(w)
 if d:
  if not old:
   old=soup.new_tag('span',attrs={'class':'crossref-details'}); em.insert_after(old)
  old.string=', '+d

def authors(w):
 out=[]
 for a in w.get('author',[]):
  family=a.get('family',''); given=a.get('given',''); initials=' '.join(x[0].upper()+'.' for x in re.findall(r'[^\W\d_]+',given) if x)
  name=html.escape(family+(', '+initials if initials else ''))
  if own(a): name='<u style="text-underline-offset: 3px; text-decoration-thickness: 1px;"><strong style="font-weight:700">Choi, S.</strong></u>'
  out.append(name)
 return ', '.join(out[:-1])+(', &amp; ' if len(out)>2 else ' &amp; ' if len(out)==2 else '')+out[-1] if out else ''

before=str(section)
metrics_snapshot=None
known=set(); dois=set()
for e in section.select('.entry'):
 t=e.find('strong').get_text(); known.add(norm(t)); a=e.find('a',href=True)
 try:
  w=None
  if a and 'doi.org/' in a['href']:
   doi=a['href'].split('doi.org/',1)[1]; dois.add(doi.lower()); w=get('https://api.crossref.org/works/'+quote(doi,safe='/')).json()['message']
  else: w=lookup(t)
  if w and norm(title(w))==norm(t) and any(own(a) for a in w.get('author',[])):
   update(e,w); dois.add(w['DOI'].lower())
 except (requests.RequestException,ValueError,KeyError) as ex: print('Existing record skipped:',t,ex)
try:
 key=os.environ.get('SERPAPI_KEY')
 if not key: raise ValueError('SERPAPI_KEY is missing')
 for start in range(0,1000,100):
  response=session.get('https://serpapi.com/search.json',params={'engine':'google_scholar_author','author_id':'y6YQ1ekAAAAJ','hl':'en','start':start,'num':100,'api_key':key},timeout=30)
  if response.status_code != 200: raise ValueError(f'SerpAPI HTTP {response.status_code}')
  data=response.json()
  if data.get('error'): raise ValueError('SerpAPI returned an error')
  if start == 0:
   metrics = {}
   for item in data.get('cited_by', {}).get('table', []):
    for name in ('citations', 'h_index'):
     value = item.get(name, {}).get('all')
     if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
      metrics[name] = value
   if set(metrics) == {'citations', 'h_index'}:
    metrics_snapshot = metrics
  rows=data.get('articles',[])
  print(f'SerpAPI returned {len(rows)} articles at offset {start}')
  if not rows: break
  for row in rows:
   t=row.get('title','')
   if not t: continue
   if norm(t) in known: continue
   try: w=lookup(t)
   except (requests.RequestException,ValueError,KeyError) as ex: print('Lookup skipped:',ex); continue
   if not w or w['DOI'].lower() in dois or not year(w) or not w.get('container-title'): continue
   venue=html.escape(w['container-title'][0]); doi=html.escape(w['DOI'],quote=True)
   fragment=BeautifulSoup(f'<div class="entry"><span class="year">{year(w)}</span><div><strong><a href="https://doi.org/{doi}" target="_blank" rel="noopener">{html.escape(title(w))}</a></strong><br/>{authors(w)}<br/><em>{venue}</em></div></div>','html.parser').div
   heading=next(h for h in section.find_all('h3') if ('Journal' if w['type']=='journal-article' else 'Conference') in h.get_text())
   heading.insert_after(fragment); update(fragment,w); known.add(norm(t)); dois.add(w['DOI'].lower())
  if len(rows)<100: break
except (requests.RequestException,ValueError,KeyError) as ex: print('Scholar unavailable:',type(ex).__name__)
if str(section)!=before:
 result=source[:match.start()]+str(section)+source[match.end():]
 result=re.sub(r'Last Updated: [A-Za-z]+ \d{4}', 'Last Updated: '+datetime.date.today().strftime('%B %Y'),result,count=1)
 P.write_text(result,encoding='utf-8')
 print('Updated publications')
else: print('No changes')

# Update Scholar metrics independently of publication changes.
# Preserve previous values and date if Scholar did not return both metrics.
if metrics_snapshot is not None:
 from zoneinfo import ZoneInfo
 current = P.read_text(encoding='utf-8')
 values = {'scholar-citations': str(metrics_snapshot['citations']),
           'scholar-h-index': str(metrics_snapshot['h_index']),
           'scholar-as-of': datetime.datetime.now(ZoneInfo('America/Chicago')).strftime('%B %Y')}
 updated = current
 for ident, value in values.items():
  pattern = r'(<span\b[^>]*\bid="'+re.escape(ident)+r'"[^>]*>)[^<]*(</span>)'
  updated, count = re.subn(pattern, lambda m: m.group(1)+value+m.group(2), updated, count=1)
  if count != 1:
   raise RuntimeError('Missing Scholar metric field: '+ident)
 if updated != current:
  P.write_text(updated, encoding='utf-8')
  print('Updated Scholar metrics')
