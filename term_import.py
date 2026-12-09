"""Import candidate character names (and nicknames) from Japanese Wikipedia.

Only called on explicit user action. No external dependencies.
"""
from __future__ import annotations

import html
from html.parser import HTMLParser
import json
import re
import unicodedata
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote, urlencode, urlsplit
from urllib.request import Request, urlopen

WIKI_API = 'https://ja.wikipedia.org/w/api.php'
USER_AGENT = 'AnimeLineFinder/1.1 (https://chatgpt.com/; desktop app, user-initiated Wikipedia queries)'


class ImportErrorUser(RuntimeError):
    """A provider/network issue safe to display to the user."""


def _get_json(url: str, params: dict, token: str = '') -> dict:
    query = urlencode(params)
    headers = {'User-Agent': USER_AGENT, 'Accept': 'application/json'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    req = Request(url + '?' + query, headers=headers)
    try:
        with urlopen(req, timeout=20) as res:
            raw = res.read(5_000_001)
            if len(raw) > 5_000_000:
                raise ImportErrorUser('取得結果が大きすぎるため、中断しました。')
        result = json.loads(raw.decode('utf-8'))
        if isinstance(result, dict) and 'error' in result:
            err = result['error']
            raise ImportErrorUser(str(err.get('info', err)) if isinstance(err, dict) else str(err))
        if isinstance(result, dict) and result.get('errors'):
            raise ImportErrorUser(str(result['errors'][0].get('message', 'APIエラー')))
        return result
    except HTTPError as exc:
        if exc.code in (401, 403):
            msg = 'サイト側からアクセスが拒否されました（403など）。'
        elif exc.code == 429:
            msg = 'アクセス制限中です。時間をおいて再試行してください。'
        else:
            msg = f'サイトへのアクセスが失敗しました（HTTP {exc.code}）。'
        raise ImportErrorUser(msg) from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise ImportErrorUser(f'ネットワークに接続できませんでした：{exc}') from exc
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ImportErrorUser('サイトから返されたデータを読み取れませんでした。') from exc


def _clean_text(s: str) -> str:
    return re.sub(r'\s+', ' ', html.unescape(s).replace('\u200b', '')).strip()


def _term_from_heading(text: str) -> dict | None:
    """Conservatively parse a Japanese character heading, not character descriptions."""
    s = _clean_text(text)
    # Character heading may end with '（CV：...）' or ' - Voice Actor'.
    s = re.sub(r'\s*[（(](?:CV|声|Voice|声優)[：:].*?[）)]', '', s, flags=re.I)
    s = re.sub(r'\s*(?:\[.*?\]|\[\d+\])$', '', s)
    s = re.sub(r'^(?:[・●■\-*#]|\d+[.)])\s*', '', s)
    s = re.split(r'\s*(?:：|:| - | ― )\s*', s, maxsplit=1)[0]
    m = re.fullmatch(r'(.{1,40}?)[（(]([ぁ-ゖァ-ヶー・ ・\s]{2,50})[）)]', s)
    reading = ''
    if m:
        s, reading = m.group(1).strip(), m.group(2).strip()
    # Avoid sentence fragments, descriptions, job titles, and improbable headings.
    if not 1 <= len(s) <= 35 or '\n' in s or any(p in s for p in ('登場人物', 'キャラクター一覧', '声優一覧')):
        return None
    if re.search(r'[。！？!?、，:：]|(?:です|ます|した|について)$', s):
        return None
    if len(s.split()) >= 5:
        return None
    if not any('\u3040' <= c <= '\u30ff' or '\u3400' <= c <= '\u9fff' for c in s):
        return None
    return {'name': s, 'reading': reading, 'aliases': ''}


class CharacterHTMLParser(HTMLParser):
    """Extract definition-list dt labels in the character section of a MediaWiki page."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.section_level = None
        self.section_active = False
        self.heading_level = 0
        self.heading_buf = []
        self.in_dt = False
        self.dt_buf = []
        self.skip_depth = 0
        self.terms = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in {'h2', 'h3', 'h4'}:
            self.heading_level = int(tag[1])
            self.heading_buf = []
        elif tag == 'dt' and self.section_active:
            self.in_dt = True
            self.dt_buf = []
        elif tag in ('sup', 'style', 'script', 'rt'):
            self.skip_depth += 1
        if tag == 'br' and self.in_dt:
            self.dt_buf.append(' ')

    def handle_data(self, data):
        if self.skip_depth:
            return
        if self.heading_level:
            self.heading_buf.append(data)
        if self.in_dt:
            self.dt_buf.append(data)

    def handle_endtag(self, tag):
        if tag in ('sup', 'style', 'script', 'rt'):
            self.skip_depth = max(0, self.skip_depth - 1)
        if self.heading_level and tag == f'h{self.heading_level}':
            heading = _clean_text(''.join(self.heading_buf)).replace('[編集]', '')
            if re.search(r'^(?:登場人物|登場キャラクター|キャラクター|主要人物|主な登場人物)', heading):
                self.section_level, self.section_active = self.heading_level, True
            elif self.section_level is not None and self.heading_level <= self.section_level:
                self.section_active = False
                self.section_level = None
            self.heading_level = 0
        if tag == 'dt' and self.in_dt:
            self.in_dt = False
            t = _term_from_heading(''.join(self.dt_buf))
            if t:
                self.terms.append(t)


def _strip_wikitext(text: str) -> str:
    s = re.sub(r'<ref\b[^>]*>.*?</ref>|<ref\b[^>]*/>', '', text, flags=re.I | re.S)
    # Simple Ruby reading markup.
    s = re.sub(r'\{\{(?:Ruby|ruby|ルビ|読み仮名)\s*\|\s*([^{}|]+)\s*\|\s*([^{}|]+)\s*\}\}', r'\1（\2）', s)
    s = re.sub(r'\[\[(?:[^\]|]*\|)?([^\]|]+)\]\]', r'\1', s)
    s = re.sub(r'\'{2,}', '', s)
    s = re.sub(r'<[^>]*>', '', s)
    s = re.sub(r'\{\{[^{}]*\}\}', '', s)
    return _clean_text(s)


_NICK_PATTERNS = (
    re.compile(r'(?:愛称|あだ名|あだな|通称|呼び名|ニックネーム)(?:は|が|で|も|：|:)?\s*「([^「」]{1,15})」'),
    re.compile(r'「([^「」]{1,15})」(?:と|って)(?:の(?:愛称|あだ名|あだな)で)?呼ばれ'),
    re.compile(r'「([^「」]{1,15})」との(?:愛称|あだ名|あだな)'),
)
_HONORIFIC = re.compile(r'(?:ちゃん|さん|くん|君|様|さま|先輩|先生)+$')


def nicknames_in(text: str) -> list[str]:
    """Nicknames stated in a character description: 愛称は「たま」, 「ヒバリ」と呼ばれている."""
    found = []
    for pattern in _NICK_PATTERNS:
        for m in pattern.finditer(text):
            nick = re.sub(r'[（(][^）)]*[）)]', '', m.group(1)).strip()
            base = _HONORIFIC.sub('', nick)
            nick = base or nick
            if nick and len(nick) <= 10 and not re.search(r'[。、，,]', nick) and nick not in found:
                found.append(nick)
    return found


def parse_wikitext_terms(wikitext: str) -> list[dict]:
    terms = []
    section_level = None
    current = None
    description: list[str] = []

    def close():
        if current is not None and description:
            text = _strip_wikitext(' '.join(description))
            current['aliases'] = ','.join(_split_aliases(current.get('aliases', '')) + nicknames_in(text))
    for line in wikitext.splitlines():
        m = re.match(r'^(={2,5})\s*(.*?)\s*\1\s*$', line)
        if m:
            level = len(m.group(1))
            heading = _strip_wikitext(m.group(2))
            if re.search(r'^(?:登場人物|登場キャラクター|キャラクター|主要人物|主な登場人物)', heading):
                section_level = level
            elif section_level is not None and level <= section_level:
                section_level = None
            close()
            current, description = None, []
            continue
        if section_level is None:
            continue
        # Japanese Wikipedia definition list commonly marks character names with ';'.
        m = re.match(r'^\s*;\s*(.*)$', line)
        if not m:
            if current is not None:
                description.append(line)
            continue
        close()
        label, *rest = re.split(r'\s*:\s*(?=\S)', m.group(1), maxsplit=1)
        t = _term_from_heading(_strip_wikitext(label))
        current, description = t, list(rest)
        if t:
            terms.append(t)
    close()
    return terms


def unique_terms(terms: list[dict]) -> list[dict]:
    result = {}
    for item in terms:
        name = item['name'].strip()
        key = unicodedata.normalize('NFKC', name).casefold().replace(' ', '')
        if not key:
            continue
        if key not in result:
            result[key] = {'name': name, 'reading': item.get('reading', ''), 'aliases': item.get('aliases', '')}
        else:
            if not result[key]['reading'] and item.get('reading'):
                result[key]['reading'] = item['reading']
            have = _split_aliases(result[key]['aliases'])
            result[key]['aliases'] = ','.join(have + [a for a in _split_aliases(item.get('aliases', '')) if a not in have])
    return list(result.values())


MIN_KANA_ALIAS = 3   # shorter kana (あん, るり, れん) match too many ordinary words


def _katakana(s: str) -> str:
    return ''.join(chr(ord(c) + 0x60) if 'ぁ' <= c <= 'ゖ' else c for c in s)


def _split_aliases(text: str) -> list[str]:
    return [a.strip() for a in re.split(r'[,、，]', text or '') if a.strip()]


def _is_kanji(c: str) -> bool:
    return '㐀' <= c <= '鿿' or c in '々〆ヶ'


def _split_by_text(name: str, text: str) -> tuple[str, str] | None:
    """Split an all-kanji name where both halves are also used alone in the article.

    雲雀丘瑠璃: the article says 「雲雀丘」 and 「瑠璃」 by themselves, while 「雲雀丘瑠」
    or 「丘瑠璃」 never appear, so the split 雲雀丘 / 瑠璃 is the only one both halves of
    which are found.
    """
    if len(name) < 3 or not all(_is_kanji(c) for c in name) or not text:
        return None
    rest = text.replace(name, '|')
    best, best_score = None, (0, 0)
    for k in range(1, len(name)):
        family, given = name[:k], name[k:]
        counts = rest.count(family), rest.count(given)
        score = (min(counts), sum(counts))
        if score > best_score:
            best, best_score = (family, given), score
    return best if best_score[0] >= 1 else None


def _split_name(name: str, reading: str, surnames: dict[str, str],
                aliases: list[str] = (), text: str = '') -> tuple[str, str] | None:
    """(surname, given name) when the split can be told; None when it is a guess."""
    parts = name.replace('　', ' ').split()
    if len(parts) == 2:
        return parts[0], parts[1]
    readings = reading.replace('　', ' ').split()
    if len(parts) != 1 or len(readings) != 2:
        return None
    family, given = readings
    if name.endswith(given) and len(name) > len(given):      # 香風タカヒロ（かふう タカヒロ）
        return name[:-len(given)], given
    if name.startswith(family) and len(name) > len(family):
        return family, name[len(family):]
    for alias in aliases:                                     # 宇治松千夜 with nickname 千夜
        if name.endswith(alias) and len(name) > len(alias) and any('㐀' <= c <= '鿿' for c in alias):
            return name[:-len(alias)], alias
    known = surnames.get(family)                              # 花小泉杏 + 花小泉桜 → 花小泉
    if known and name.startswith(known) and len(name) > len(known):
        return known, name[len(known):]
    if len(name) == 2:
        return name[0], name[1]
    return _split_by_text(name, text)


def add_name_parts(terms: list[dict], text: str = '') -> list[dict]:
    """Put the family name, given name and their readings into the aliases.

    Kanji are split only when the source shows where (a space in the name, kana
    matching the reading, or several characters sharing a family-name reading);
    otherwise only the readings are added. 'ココア / 保登心愛' becomes the name
    保登心愛 with the alias ココア.
    """
    import os
    items = []
    for t in terms:
        name, aliases = t['name'].strip(), _split_aliases(t.get('aliases', ''))
        if ' / ' in name:
            *others, name = [p.strip() for p in name.split(' / ') if p.strip()]
            aliases = others + aliases
        items.append({'name': name, 'reading': (t.get('reading') or '').strip(), 'aliases': aliases})
    groups: dict[str, set[str]] = {}
    for t in items:
        readings = t['reading'].split()
        if len(readings) == 2 and len(t['name'].split()) == 1:
            groups.setdefault(readings[0], set()).add(t['name'])
    surnames = {}
    for t in items:                         # family names already known from a sure split
        readings = t['reading'].split()
        split = _split_name(t['name'], t['reading'], {}, t['aliases'])
        if split and len(readings) == 2 and len(t['name'].split()) == 1:
            surnames.setdefault(readings[0], split[0])
    for family, names in groups.items():
        if family in surnames:
            continue
        prefix = os.path.commonprefix(sorted(names))
        if len(names) >= 2 and prefix and all(len(n) > len(prefix) for n in names):
            surnames[family] = prefix
    result = []
    for t in items:
        name, aliases = t['name'], t['aliases']
        extra = []
        split = _split_name(name, t['reading'], surnames, aliases, text)
        if split:
            extra.extend(split)
        elif '・' in name:                                     # ティッピー・ゴールデン…
            extra.append(name.split('・')[0])
        readings = t['reading'].split()
        if len(readings) == 2:
            for kana in readings:
                if len(kana) >= MIN_KANA_ALIAS:
                    extra.extend([kana, _katakana(kana)])
        seen = {re.sub(r'\s', '', name)}
        merged = []
        for a in aliases + extra:
            key = re.sub(r'\s', '', a)
            if len(key) >= 1 and key not in seen:
                seen.add(key)
                merged.append(a)
        result.append({'name': name, 'reading': t['reading'], 'aliases': ','.join(merged)})
    return result


def wikipedia_search(keyword: str) -> list[dict]:
    keyword = keyword.strip()
    if not keyword:
        return []
    parts = urlsplit(keyword)
    if parts.hostname in ('ja.wikipedia.org', 'www.ja.wikipedia.org') and parts.path.startswith('/wiki/'):
        title = unquote(parts.path[len('/wiki/'):]).replace('_', ' ')
        return [{'id': title, 'title': title, 'url': 'https://ja.wikipedia.org/wiki/' + quote(title.replace(' ', '_'))}]
    doc = _get_json(WIKI_API, {'action': 'query', 'list': 'search', 'srsearch': keyword, 'srnamespace': '0', 'srlimit': '12', 'format': 'json'})
    return [{'id': it['title'], 'title': it['title'], 'url': 'https://ja.wikipedia.org/wiki/' + quote(it['title'].replace(' ', '_'))}
            for it in doc.get('query', {}).get('search', [])]


def wikipedia_terms(page_title: str) -> list[dict]:
    doc = _get_json(WIKI_API, {'action': 'parse', 'page': page_title, 'prop': 'text|wikitext', 'format': 'json'})
    if not isinstance(doc.get('parse'), dict):
        raise ImportErrorUser('Wikipediaの記事を取得できませんでした。')
    parse = doc['parse']
    parser = CharacterHTMLParser()
    parser.feed(parse.get('text', {}).get('*', ''))
    wikitext = parse.get('wikitext', {}).get('*', '')
    terms = unique_terms(parse_wikitext_terms(wikitext) + parser.terms)
    return add_name_parts(terms, _strip_wikitext(wikitext))


def merge_terms(original: list[dict], selected: list[dict]) -> tuple[list[dict], int, int]:
    """Do not overwrite manually-entered data: fill a blank reading, and append
    aliases that are not registered yet (existing aliases are kept as they are)."""
    result = [dict(x) for x in original]
    by_name = {unicodedata.normalize('NFKC', x['name']).casefold().replace(' ', ''): x for x in result if x.get('name')}
    added = updated = 0
    for item in unique_terms(selected):
        key = unicodedata.normalize('NFKC', item['name']).casefold().replace(' ', '')
        if key in by_name:
            existing = by_name[key]
            changed = False
            if not existing.get('reading') and item.get('reading'):
                existing['reading'] = item['reading']
                changed = True
            have = _split_aliases(existing.get('aliases', ''))
            keys = {re.sub(r'\s', '', a) for a in have} | {key}
            new = [a for a in _split_aliases(item.get('aliases', '')) if re.sub(r'\s', '', a) not in keys]
            if new:
                existing['aliases'] = ','.join(have + list(dict.fromkeys(new)))
                changed = True
            if changed:
                updated += 1
        else:
            result.append(dict(item))
            by_name[key] = result[-1]
            added += 1
    return result, added, updated
