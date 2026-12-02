#!/usr/bin/env python3
"""책 정보 수집 — data/issues/**/*.json · data/house/*.json 의 모든 추천 항목마다

  1) 카카오 책 검색 API로 ISBN 찾기 (알라딘 Open API는 2026-10-30 서비스 종료)
  2) 알라딘 상품 페이지(wproduct.aspx?ISBN=)의 JSON-LD·분류·정가·쪽수로 표지·가격·분류
  3) 알라딘 상품 페이지 소개 블록(getContents Introduce)으로 책소개·목차
  카카오 키: .secrets/supabase.json → kakao.rest_api_key (또는 KAKAO_REST_KEY 환경변수)
  (예스24 검색은 스크립트 접근 시 메인으로 돌려보내 오매칭 위험 → 쓰지 않음. 목차가 없으면 비워 둠)

결과는 data/cache/books/<isbn13>.json. 표지는 알라딘 이미지 주소(cover500)를 그대로 씀.
찾은 ISBN은 각 항목의 isbn13 으로 고정되고, 검색 결과는 data/cache/match.json 에 캐시.
잘못 잡힌 책은 항목의 isbn13 을 손으로 고치고, 알라딘에 없는 책은 "none".

  python3 fetch.py                 # 전체 (이미 받은 책은 건너뜀)
  python3 fetch.py teum            # 경로에 'teum' 이 들어간 목록만
  python3 fetch.py --refresh       # 캐시 무시
  python3 fetch.py --reparse       # 받아 둔 html로 소개·목차만 다시 파싱
"""
from __future__ import annotations

import html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
BOOKS = os.path.join(ROOT, 'data', 'cache', 'books')
COVERS = os.path.join(ROOT, 'data', 'cache', 'covers')
RAW = os.path.join(ROOT, 'data', 'cache', 'raw')
UA = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129 Safari/537.36'
REFRESH = '--refresh' in sys.argv
REPARSE = '--reparse' in sys.argv  # 네트워크 없이 raw 캐시로 소개·목차만 다시 파싱
FILL = '--fill' in sys.argv  # 이미 받은 책 중 소개·목차가 빈 책만 다음 책 페이지로 보충


def kakao_key():
    key = os.environ.get('KAKAO_REST_KEY')
    p = os.path.join(ROOT, '.secrets', 'supabase.json')
    if not key and os.path.exists(p):
        key = (json.load(open(p, encoding='utf-8')).get('kakao') or {}).get('rest_api_key')
    if not key:
        sys.exit('카카오 REST 키가 없습니다 (KAKAO_REST_KEY 환경변수 또는 .secrets/supabase.json kakao.rest_api_key)')
    return key


KEY = kakao_key()
_last = {}


def get(url, referer=None, host_gap=3.0, headers=None):
    host = urllib.parse.urlparse(url).netloc
    wait = host_gap - (time.time() - _last.get(host, 0))
    if wait > 0:
        time.sleep(wait)
    req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept-Language': 'ko-KR,ko;q=0.9',
                                               **({'Referer': referer} if referer else {}), **(headers or {})})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=25) as r:
                body = r.read()
            _last[host] = time.time()
            for enc in ('utf-8', 'cp949'):
                try:
                    return body.decode(enc)
                except UnicodeDecodeError:
                    pass
            return body.decode('utf-8', 'ignore')
        except Exception as e:  # noqa: BLE001
            _last[host] = time.time()
            if attempt == 2:
                print('   ! 실패', url[:90], e)
                return ''
            time.sleep(4 * (attempt + 1))


def kakao_search(query, target=None, size=20):
    """카카오 책 검색 → [{title, author, translator, publisher, isbn13, isbn10, status, price, thumb, date, contents}]"""
    q = {'query': query, 'size': size, **({'target': target} if target else {})}
    txt = get('https://dapi.kakao.com/v3/search/book?' + urllib.parse.urlencode(q), host_gap=0.3,
              headers={'Authorization': f'KakaoAK {KEY}'})
    try:
        docs = json.loads(txt).get('documents') or []
    except ValueError:
        print('   ! 카카오 응답 오류, 건너뜀:', query)
        return []
    out = []
    for d in docs:
        parts = (d.get('isbn') or '').split()
        out.append({'title': d.get('title', ''), 'author': ', '.join(d.get('authors') or []),
                    'translator': ', '.join(d.get('translators') or []), 'publisher': d.get('publisher', ''),
                    'isbn13': next((x for x in parts if len(x) == 13), ''), 'isbn10': next((x for x in parts if len(x) == 10), ''),
                    'status': d.get('status', ''), 'price': d.get('price'), 'thumb': d.get('thumbnail', ''),
                    'date': (d.get('datetime') or '')[:10], 'contents': d.get('contents', '')})
    return out


def api(op, **params):
    """예전 알라딘 Open API 자리 (2026-10-30 종료). ItemSearch 만 카카오 검색으로 흉내 낸다 (tools/edit.py search 용)."""
    if op != 'ItemSearch':
        return {}
    return {'item': [{'isbn13': x['isbn13'], 'title': x['title'], 'author': x['author'], 'publisher': x['publisher'],
                      'pubDate': x['date'], 'priceStandard': x['price']} for x in kakao_search(params.get('Query', ''), size=params.get('MaxResults', 10))]}


def norm(s):
    return re.sub(r'[\s·・,.\-()（）\[\]:;!?「」『』《》<>]', '', (s or '')).lower()


MATCH_PATH = os.path.join(ROOT, 'data', 'cache', 'match.json')
MATCH = json.load(open(MATCH_PATH, encoding='utf-8')) if os.path.exists(MATCH_PATH) else {}


def find_item(book):
    """제목·출판사·저자로 검색해 가장 잘 맞는 상품 하나. 결과는 data/cache/match.json 에 캐시
    (못 찾은 책은 30일 뒤 다시 시도 — 출간 전 소개된 책이 나중에 등록되는 경우)."""
    if book.get('isbn13'):
        return book['isbn13']
    mk = norm(book['title']) + '|' + norm(book.get('publisher'))
    hit = MATCH.get(mk)
    if hit and (hit.get('isbn') or time.time() - hit.get('t', 0) < 30 * 86400):
        return hit.get('isbn')
    main = re.split(r'\s+-\s+|\s*:\s+|\s*＞', book['title'])[0].strip() or book['title']  # 부제 떼고 검색
    want_t, want_p, want_a = norm(main), norm(book.get('publisher')), norm((book.get('author') or '').split('·')[0].split(',')[0])
    best, best_score, items = None, -1, []
    for q in ([book.get('search')] if book.get('search') else []) + [f"{main} {book.get('publisher') or ''}".strip(), main]:
        items = [it for it in kakao_search(q) if it['isbn13']]
        for it in items:
            t, p, au = norm(html.unescape(it.get('title', ''))), norm(it.get('publisher')), norm(it.get('author'))
            score = 0
            if want_p and p and (want_p in p or p in want_p):
                score += 5
            if want_t and (t.startswith(want_t) or want_t.startswith(t.split('-')[0][:len(want_t)])):
                score += 5
            elif want_t[:8] and want_t[:8] in t:
                score += 3
            if want_a and len(want_a) >= 2 and want_a[:3] in au:
                score += 3
            if it.get('status') == '정상판매':
                score += 1
            if want_t and t == want_t:  # 「주님」이 「주님의 기도」에 잡히지 않게: 제목이 똑같으면 우선
                score += 3
            if score > best_score:
                best, best_score = it, score
        if best_score >= 9:
            break
    isbn = best.get('isbn13') if best and best_score >= 8 else None
    if not isbn:
        print(f'   ? 일치 없음: {book["title"]} / {book.get("publisher")} → 후보', [(html.unescape(i["title"])[:24], i["publisher"]) for i in items[:3]])
    MATCH[mk] = {'isbn': isbn, 't': int(time.time()), 'score': round(best_score, 1)}
    return isbn


def clean_html(fragment):
    t = re.sub(r'(?is)<(script|style).*?</\1>', '', fragment)
    t = re.sub(r'(?i)<br\s*/?>|</p>|</li>|</div>', '\n', t)
    t = re.sub(r'<[^>]+>', '', t)
    t = html.unescape(t).replace('\xa0', ' ')
    lines = [re.sub(r'[ \t]+', ' ', ln).strip() for ln in t.split('\n')]
    out, blank = [], False
    for ln in lines:
        if not ln:
            blank = True
            continue
        if blank and out:
            out.append('')
        out.append(ln)
        blank = False
    return '\n'.join(out).strip()


def parse_contents(raw):
    """getContents(Introduce) html → {제목: 본문}. 블록은 Ere_prod_mconts_box 단위."""
    raw = re.sub(r'(?is)<(script|style).*?</\1>', '', raw)
    blocks = {}
    for part in re.split(r'class="Ere_prod_mconts_box"', raw)[1:]:
        tm = re.search(r'(?is)class="Ere_prod_mconts_LS"[^>]*>(.*?)</div>', part)
        title = clean_html(tm.group(1)) if tm else ''
        if title == '목차':
            full = re.search(r'(?is)id="div_TOC_All"[^>]*>(.*?)(?:<a [^>]*>\s*접기|</div>\s*<div class="Ere_line2")', part)
            short = re.search(r'(?is)id="div_TOC_Short"[^>]*>(.*?)</div>', part)
            body = clean_html((full or short).group(1)) if (full or short) else ''
        else:
            bm = re.search(r'(?is)class="Ere_prod_mconts_R"[^>]*>(.*?)<div class="Ere_line2"', part)
            body = clean_html(bm.group(1)) if bm else ''
        body = re.sub(r'\n?(접기|펼치기|더보기)\s*$', '', body).strip()
        if title and body and title not in blocks:
            blocks[title] = body
    return blocks


def aladin_contents(isbn10, item_id, isbn13):
    """상품 페이지의 '책소개' 지연 로딩 블록 (원본 html은 data/cache/raw 에 보관 → --reparse)"""
    rp = os.path.join(RAW, f'{isbn13}.html')
    if os.path.exists(rp) and not REFRESH:
        raw = open(rp, encoding='utf-8').read()
    else:
        ref = f'https://www.aladin.co.kr/shop/wproduct.aspx?ItemId={item_id}'
        raw = get(f'https://www.aladin.co.kr/shop/product/getContents.aspx?ISBN={isbn10}&name=Introduce&type=0&infoType=0&date={time.localtime().tm_hour}', referer=ref)
        if raw:
            open(rp, 'w', encoding='utf-8').write(raw)
    return parse_contents(raw)


def daum_contents(isbn13):
    """알라딘에 소개·목차가 없을 때 보충: 카카오 책 검색 → 다음 책 페이지(자료 출처는 대부분 인터넷 교보문고).
    → {'책소개': …, '목차': …, '출판사서평': …, '_from': '인터넷 교보문고'}. 원본 html은 data/cache/raw/daum-<ISBN>.html"""
    if not re.fullmatch(r'\d{13}', isbn13 or ''):
        return {}
    rp = os.path.join(RAW, f'daum-{isbn13}.html')
    if os.path.exists(rp) and not REFRESH:
        raw = open(rp, encoding='utf-8').read()
    else:
        txt = get('https://dapi.kakao.com/v3/search/book?' + urllib.parse.urlencode({'query': isbn13, 'target': 'isbn', 'size': 1}),
                  host_gap=0.3, headers={'Authorization': f'KakaoAK {KEY}'})
        try:
            url = ((json.loads(txt).get('documents') or [{}])[0]).get('url') or ''
        except ValueError:
            url = ''
        raw = get(url, host_gap=2.0) if url.startswith('https://search.daum.net/') else ''
        if raw:
            open(rp, 'w', encoding='utf-8').write(raw)
    raw = re.sub(r'(?is)<(script|style).*?</\1>', '', raw or '')
    raw = re.sub(r'(?is)<span class="ellipsis">.*?</span>', '', raw)
    blocks = {}
    for part in re.split(r'<h3 class="tit">', raw)[1:]:
        title = clean_html(part.split('</h3>', 1)[0])
        if title not in ('책소개', '목차', '출판사서평'):
            continue
        part = re.split(r'<div[^>]*class="info_section', part, 1)[0]
        bm = re.search(r'(?is)<p class="desc">(.*?)</p>', part)
        body = clean_html(bm.group(1)) if bm else ''
        if body and title not in blocks:
            blocks[title] = body
        src = re.search(r'출처\s*:(?:&nbsp;|\s)*<span class="f_nb">([^<]+)', part)
        if src and body:
            blocks['_from'] = src.group(1).strip()
    return blocks


GENERIC_INTRO = re.compile(r'교양서이다|종교서적|전문서적|이론서입니다|정부간행물|에 관한 도서|다룬 도서|신앙생활을 돌아보고')


def generic_intro(text, title):
    """교보문고가 자동으로 붙인 듯한 틀 문장('▶ ○○에 관한 내용을 담은 전문서적입니다' 등)이나 제목만 있는 소개는 쓰지 않는다"""
    t = (text or '').strip()
    return norm(t) == norm(title) or (len(t) < 160 and (t.startswith('▶') or bool(GENERIC_INTRO.search(t))))


def fill_missing(rec):
    """소개 또는 목차가 빈 책을 다음 책 페이지(교보문고 자료)로 보충. 바뀌면 True"""
    if rec.get('intro') and rec.get('toc'):
        return False
    blocks = daum_contents(rec.get('isbn13'))
    if generic_intro(blocks.get('책소개'), rec.get('title', '')):
        blocks.pop('책소개', None)
    changed = False
    for key, field in (('책소개', 'intro'), ('목차', 'toc'), ('출판사서평', 'publisherReview')):
        if blocks.get(key) and not rec.get(field):
            rec[field] = blocks[key]
            changed = True
    if changed and 'daum' not in rec['sources']:
        rec['sources'].append('daum')
        rec['contentsFrom'] = blocks.get('_from', '')
    return changed


STOCK = {'https://schema.org/OutOfStock': '품절', 'https://schema.org/Discontinued': '절판', 'https://schema.org/SoldOut': '품절'}


def aladin_page(isbn):
    """알라딘 상품 페이지 → 예전 ItemLookUp 과 같은 모양의 기록. 페이지가 없으면 카카오 정보만으로."""
    k = next(iter(kakao_search(isbn, target='isbn', size=1)), None) if not isbn.startswith('K') else None
    p = get(f'https://www.aladin.co.kr/shop/wproduct.aspx?ISBN={isbn}')
    ld = {}
    for m in re.finditer(r'(?s)<script type="application/ld\+json">(.*?)</script>', p or ''):
        try:
            j = json.loads(m.group(1))
        except ValueError:
            continue
        if j.get('@type') == 'Book':
            ld = j
            break
    if not ld and not k:
        print('   ! 조회 실패', isbn)
        return None

    def rx(pat, flags=0):
        m = re.search(pat, p or '', flags)
        return html.unescape(m.group(1)).strip() if m else ''
    item_id = rx(r'wproduct\.aspx\?ItemId=(\d+)')
    kcode = rx(r'ISBN=(K\d{6,})') or (re.search(r'/(k\d{6,})_\d', ld.get('image') or '') or [None, ''])[1].upper()  # 소개·목차 블록은 알라딘 상품 코드(K…)로만 열림
    cat = rx(r'(?s)id="ulCategory"[^>]*>(.*?)</ul>')
    cat = re.sub(r'<[^>]+>', '', cat).replace('\xa0', ' ')
    cat = re.split(r'\s*접기\s*', cat.strip())[0] if cat else ''
    cat = '>'.join(x.strip() for x in cat.split('>') if x.strip())
    std = rx(r'정가</div><div class="Ritem"><del>([\d,]+)원') or rx(r'정가[^<]{0,20}</div>\s*<div class="Ritem">\s*(?:<del>)?([\d,]+)원')
    work = (ld.get('workExample') or [{}])[0] if ld else {}
    offer = ld.get('offers') or {}
    cover = ld.get('image') or ''
    status = ''
    if k and ('절판' in k['status'] or '품절' in k['status']):
        status = '절판' if '절판' in k['status'] else '품절'
    elif STOCK.get(offer.get('availability')):
        status = STOCK[offer['availability']]
    auth = ld.get('author') or {}
    auth = auth[0] if isinstance(auth, list) and auth else auth
    if k:
        author = k['author'] + (' (지은이)' if k['author'] else '') + (f", {k['translator']} (옮긴이)" if k['translator'] else '')
    else:
        author = (auth.get('name') or '') + ' (지은이)'
    return {
        'isbn13': isbn,
        'isbn10': (k or {}).get('isbn10') or '',
        'kcode': kcode,
        'itemId': int(item_id) if item_id else None,
        'title': html.unescape(ld.get('name') or (k or {}).get('title', '')),
        'subTitle': re.sub(r'^\s*-\s*', '', rx(r'<span class="Ere_sub1_title">(.*?)</span>')),
        'originalTitle': rx(r'원제\s*:\s*([^<]+)<'),
        'author': author,
        'authors': [],
        'publisher': ((ld.get('publisher') or {}).get('name') if isinstance(ld.get('publisher'), dict) else '') or (k or {}).get('publisher', ''),
        'pubDate': work.get('datePublished') or (k or {}).get('date', ''),
        'priceStandard': int(std.replace(',', '')) if std else (k or {}).get('price'),
        'priceSales': offer.get('price'),
        'pages': int(rx(r'(\d+)쪽')) if rx(r'(\d+)쪽') else None,
        'category': cat,
        'series': '',
        'description': (k or {}).get('contents') or html.unescape(ld.get('description') or ''),
        'coverUrl': cover.replace('/cover500/', '/cover200/') if cover else (k or {}).get('thumb', ''),
        'link': ld.get('url') or '',
        'stockStatus': status,
        'toc': '', 'intro': '', 'publisherReview': '',
        'fetchedAt': time.strftime('%Y-%m-%d %H:%M'),
        'sources': [s for s, ok in (('aladin-product', bool(ld)), ('kakao', bool(k))) if ok],
    }


def fetch_book(book):
    isbn = find_item(book)
    if not isbn:
        return None
    path = os.path.join(BOOKS, f'{isbn}.json')
    if os.path.exists(path) and REPARSE:
        rec = json.load(open(path, encoding='utf-8'))
        blocks = aladin_contents(rec['isbn10'], rec['itemId'], rec['isbn13'])
        rec['intro'] = blocks.get('책소개', rec['intro'] if 'aladin-page' not in rec['sources'] else '')
        rec['toc'] = blocks.get('목차', '')
        rec['publisherReview'] = next((v for k, v in blocks.items() if '출판사' in k), '')
        rec.pop('extra', None)
        json.dump(rec, open(path, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
        return isbn
    if os.path.exists(path) and FILL and not REFRESH:
        rec = json.load(open(path, encoding='utf-8'))
        if fill_missing(rec):
            json.dump(rec, open(path, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
            print(f"   + 보충 {isbn} {rec['title'][:30]}  (목차 {'O' if rec['toc'] else '-'} · 소개 {'O' if rec['intro'] else '-'})")
        return isbn
    if os.path.exists(path) and not REFRESH:
        return isbn
    rec = aladin_page(isbn)
    if not rec:
        return None
    # 상품 페이지 소개 블록
    code = rec.get('kcode') or rec['isbn10'] or (rec['isbn13'] if rec['isbn13'].startswith('K') else '')
    if code and rec['itemId']:
        blocks = aladin_contents(code, rec['itemId'], rec['isbn13'])
        if blocks:
            rec['sources'].append('aladin-page')
        for k, v in blocks.items():
            if k == '책소개' and not rec['intro']:
                rec['intro'] = v
            elif k == '목차' and not rec['toc']:
                rec['toc'] = v
            elif '출판사' in k and not rec['publisherReview']:
                rec['publisherReview'] = v
    fill_missing(rec)  # 알라딘에 소개·목차가 없으면 다음 책 페이지(교보문고 자료)로
    rec['cover500'] = (rec['coverUrl'] or '').replace('/cover200/', '/cover500/').replace('/coversum/', '/cover500/')
    json.dump(rec, open(path, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    return rec['isbn13']


def all_lists():
    """data/issues/<매체>/<호>.json 과 data/house/<목록>.json"""
    for base in ('issues', 'house'):
        root = os.path.join(ROOT, 'data', base)
        for dp, _, fns in os.walk(root):
            for fn in sorted(fns):
                if fn.endswith('.json') and not fn.startswith('_'):
                    yield os.path.join(dp, fn)


def main():
    os.makedirs(BOOKS, exist_ok=True)
    os.makedirs(RAW, exist_ok=True)
    only = [a for a in sys.argv[1:] if not a.startswith('--')]
    ok = miss = 0
    try:
        for path in all_lists():
            rel = os.path.relpath(path, os.path.join(ROOT, 'data'))
            if only and not any(o in rel for o in only):
                continue
            doc = json.load(open(path, encoding='utf-8'))
            changed = False
            for it in doc.get('items', []):
                if it.get('isbn13') == 'none' or str(it.get('isbn13') or '').startswith('custom-'):
                    continue
                isbn = fetch_book(it)
                if isbn:
                    ok += 1
                    if it.get('isbn13') != isbn:
                        it['isbn13'] = isbn
                        changed = True
                else:
                    miss += 1
            if changed:  # 찾은 ISBN을 고정 → 다음부터 검색 생략. 잘못 잡히면 손으로 고치고, 없는 책은 "none"
                json.dump(doc, open(path, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
                print(f'  ✓ {rel}')
    finally:
        json.dump(MATCH, open(MATCH_PATH, 'w', encoding='utf-8'), ensure_ascii=False, indent=0)
    print(f'■ 도서 정보: 연결 {ok}건, 못 찾음 {miss}건')


if __name__ == '__main__':
    main()
