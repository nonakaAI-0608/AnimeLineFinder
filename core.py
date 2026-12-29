"""AnimeLineFinder core: local project storage, subtitle parsing/search and Whisper CLI.
No network operations are performed by this module.
"""
from __future__ import annotations

import bisect
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import unicodedata
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

VIDEO_EXTS = {'.mkv', '.mp4', '.avi', '.mov', '.webm', '.m4v', '.ts', '.m2ts'}
# 初回起動時に作る「サンプル作品」の用語（登録形式の例）。自由に編集・削除できます。
SAMPLE_TERMS = [
    {'name': '山田太郎', 'reading': 'やまだ たろう', 'aliases': 'タロウ,太郎'},
    {'name': 'サンプル学園', 'reading': 'さんぷるがくえん', 'aliases': ''},
]


def data_dir() -> Path:
    override = os.environ.get('ANIME_LINE_FINDER_DATA')
    if override:
        return Path(override)
    if os.name == 'nt':
        return Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'AnimeLineFinder'
    return Path.home() / '.local' / 'share' / 'AnimeLineFinder'


def normalize(s: str) -> str:
    return ''.join(unicodedata.normalize('NFKC', s).casefold().split())


def parse_time(s: str) -> float:
    s = s.strip().replace(',', '.')
    parts = s.split(':')
    if len(parts) not in (2, 3):
        raise ValueError(f'Invalid time: {s}')
    if len(parts) == 2:
        minutes, seconds = parts
        return int(minutes) * 60 + float(seconds)
    hours, minutes, seconds = parts
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def format_time(seconds: float, milliseconds=False) -> str:
    seconds = max(0., seconds)
    n = int(round(seconds * 1000))
    h, rem = divmod(n, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f'{h:02}:{m:02}:{s:02},{ms:03}' if milliseconds else f'{h:02}:{m:02}:{s:02}'


@dataclass
class Cue:
    start: float
    end: float
    text: str


def read_srt(path: Path) -> list[Cue]:
    raw = path.read_bytes()
    text = None
    # Decoding arbitrary Shift-JIS bytes as UTF-16 can succeed but produce garbage.
    codecs = ('utf-16', 'utf-8-sig', 'cp932') if raw.startswith((b'\xff\xfe', b'\xfe\xff')) else ('utf-8-sig', 'cp932')
    for codec in codecs:
        try:
            text = raw.decode(codec)
            break
        except UnicodeError:
            continue
    if text is None:
        text = raw.decode('utf-8', errors='replace')
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    cues: list[Cue] = []
    time_re = re.compile(r'(\d{1,2}:)?\d{1,2}:\d{1,2}[,.]\d{1,3}\s*-->\s*(\d{1,2}:)?\d{1,2}:\d{1,2}[,.]\d{1,3}')
    for block in re.split(r'\n\s*\n', text):
        lines = block.strip().splitlines()
        for n, line in enumerate(lines):
            if not time_re.fullmatch(line.strip()):
                continue
            left, right = line.strip().split('-->', 1)
            try:
                start, end = parse_time(left), parse_time(right)
            except ValueError:
                break
            spoken = ' '.join(re.sub(r'<[^>]*>', '', x).strip() for x in lines[n + 1:]).strip()
            if spoken and end >= start:
                cues.append(Cue(start, end, spoken))
            break
    return cues


def write_srt(path: Path, cues: Iterable[Cue]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    blocks = []
    for i, cue in enumerate(cues, 1):
        blocks.append(f'{i}\n{format_time(cue.start, True)} --> {format_time(cue.end, True)}\n{cue.text}')
    path.write_text('\n\n'.join(blocks) + '\n', encoding='utf-8-sig')



def _split_text_pieces(text: str, maximum: int) -> list[str]:
    """Sentence/punctuation-first division of a transcript.

    When timestamps exist only for an entire Whisper segment, time within the
    segment cannot be recovered exactly; the caller uses proportional estimates.
    """
    text = ' '.join(text.split()).strip()
    if not text:
        return []
    maximum = max(5, int(maximum))
    chunks = []
    # Keep punctuation and closing Japanese quotes on the preceding phrase.
    sentences = re.findall(r'.*?[。！？!?]+[」』）\)]*|.+$', text)
    for sentence in sentences:
        if not sentence:
            continue
        while len(sentence) > maximum:
            left = sentence[:maximum]
            # Prefer a near-by comma or explicit space rather than cutting a word.
            cuts = [m.end() for m in re.finditer(r'[、，,；;：:\s]', left)]
            cuts = [k for k in cuts if k >= max(5, int(maximum * 0.45))]
            cut = cuts[-1] if cuts else maximum
            chunks.append(sentence[:cut].strip())
            sentence = sentence[cut:].strip()
        if sentence:
            chunks.append(sentence)
    return chunks


def split_cues(cues: Iterable[Cue], max_chars: int = 24, max_seconds: float = 4.0) -> list[Cue]:
    """Split long SRT cues into short searchable phrases.

    This fallback is deliberately an approximation: without word-level timing
    exact boundaries cannot be inferred from an old SRT. A newly transcribed
    Anime Whisper clip instead uses word timestamps when supported.
    """
    max_chars = max(5, int(max_chars))
    max_seconds = max(0.5, float(max_seconds))
    result: list[Cue] = []
    for cue in cues:
        start = max(0., float(cue.start))
        end = max(start, float(cue.end))
        text = ' '.join(cue.text.split()).strip()
        if not text:
            continue
        if len(text) <= max_chars and end - start <= max_seconds:
            result.append(Cue(start, end, text))
            continue
        fragments = _split_text_pieces(text, max_chars)
        # Additional duration-based splitting, using a proportional character
        # estimate. Avoid cutting text into single characters solely because
        # the model reported an implausibly long timestamp for a short phrase.
        bounded = []
        total_length = sum(len(p) for p in fragments)
        for fragment in fragments:
            estimated_time = (end-start) * len(fragment) / total_length
            desired_parts = int(__import__('math').ceil(estimated_time / max_seconds))
            if desired_parts > 1 and len(fragment) >= 6:
                width = max(1, int(__import__('math').ceil(len(fragment) / desired_parts)))
                bounded.extend(fragment[i:i+width] for i in range(0, len(fragment), width))
            else:
                bounded.append(fragment)
        fragments = [p for p in bounded if p]
        # Compute a single cumulative mapping instead of splitting multiple
        # times; lengths only approximate speech timing.
        total_letters = sum(len(p) for p in fragments)
        elapsed = 0
        for fragment in fragments:
            a = start + (end-start)*elapsed/total_letters
            elapsed += len(fragment)
            b = start + (end-start)*elapsed/total_letters
            result.append(Cue(round(a, 3), round(max(a+0.01, b), 3), fragment))
    return result



def suspicious_transcript_reason(text: str) -> str:
    """Heuristic warning only, never proof of ASR hallucination.

    In particular an actor might intentionally repeat a syllable, so keep
    questionable lines in the SRT and make hiding optional in the UI.
    """
    plain = re.sub(r'[\s、。，．.！？!?…「」『』・ー～〜,]+', '', text)
    if len(plain) < 8:
        return ''
    if re.search(r'([^\W\d_])\1{7,}', plain, flags=re.UNICODE):
        return '同じ文字が長く連続'
    if re.search(r'(.{2,8}?)\1{3,}', plain):
        return '同じ音節が多数回連続'
    return ''


def cue_suspicion(cues: list[Cue]) -> dict[int, str]:
    """Mark suspicious lines and nearby repeated lines; do not erase data."""
    reasons = {}
    for i, cue in enumerate(cues):
        reason = suspicious_transcript_reason(cue.text)
        if reason:
            reasons[i] = reason
    # Same or almost identical phrase on 3+ adjacent short cues in <25sec.
    canon = [re.sub(r'[\s、。，．.！？!?…「」『』,]+', '', c.text) for c in cues]
    i = 0
    while i < len(cues):
        j = i+1
        while (j < len(cues) and canon[i] and canon[j] == canon[i]
               and cues[j].start - cues[i].start <= 25.0):
            j += 1
        if j - i >= 3:
            for k in range(i, j):
                reasons.setdefault(k, '近接する同じセリフが多数回連続')
        i = j
    return reasons


def cue_identity(video_path: str, start: float, text: str) -> str:
    """Stable per-line playback adjustment within a project and SRT version."""
    payload = f'{os.path.normcase(video_path)}\0{round(start * 1000)}\0{text}'
    return hashlib.sha1(payload.encode('utf-8')).hexdigest()[:20]


def playback_seek_time(cue_start: float, preroll: float, adjustment: float) -> float:
    """Positive adjustment plays later; negative adjustment plays earlier."""
    return max(0.0, float(cue_start) - max(0., float(preroll)) + float(adjustment))


def make_prompt(title: str, terms: list[dict], limit: int = 360) -> str:
    # Initial prompt is a weak bias, never a guaranteed word-level dictionary.
    prefix = f'日本語アニメ「{title}」の会話。作品中の固有名詞: '
    chunks = []
    for t in terms:
        name = t.get('name', '').strip()
        if not name:
            continue
        reading = t.get('reading', '').strip()
        chunk = f'{name}（{reading}）' if reading else name
        candidate = prefix + '、'.join(chunks + [chunk]) + '。'
        if len(candidate) > limit:
            break
        chunks.append(chunk)
    return prefix + '、'.join(chunks) + '。' if chunks else f'日本語アニメ「{title}」の会話。'


MAX_EXPANSIONS = 200


def expansions(query: str, terms: list[dict]) -> list[str]:
    """Search patterns for a query: a registered name/reading/alias inside the query
    is swapped for each of its other spellings.

    'ヒバリちゃん' also searches 'ひばりちゃん' and '雲雀丘ちゃん'; a query naming two
    characters expands both. The longest registered spelling found is swapped, so
    '花小泉杏' is not treated as '花小泉' + '杏'.
    """
    q = normalize(query)
    if not q:
        return []
    result = [q]
    for item in terms:
        variations = [item.get('name', ''), item.get('reading', '')]
        variations.extend(v.strip() for v in item.get('aliases', '').replace('、', ',').split(','))
        spellings = list(dict.fromkeys(normalize(v) for v in variations if normalize(v)))
        if len(spellings) < 2:
            continue
        longest_first = sorted(spellings, key=len, reverse=True)
        for pattern in list(result):
            found = next((s for s in longest_first if s in pattern), None)
            if found is None:
                continue
            for other in spellings:
                candidate = pattern.replace(found, other)
                if candidate not in result:
                    result.append(candidate)
            if len(result) >= MAX_EXPANSIONS:
                return result[:MAX_EXPANSIONS]
    return result


class CueIndex:
    """Parsed SRT with every line normalized once.

    ``joined`` is all normalized lines concatenated (exactly what the old
    per-window merging produced) and ``offsets[k]`` is where line ``k`` starts
    in it, so a match position maps back to its line with one bisect.
    """

    def __init__(self, cues: list[Cue]):
        self.cues = cues
        self.norms = [normalize(c.text) for c in cues]
        self.offsets = [0]
        for text in self.norms:
            self.offsets.append(self.offsets[-1] + len(text))
        self.joined = ''.join(self.norms)
        self._warnings: dict[int, str] | None = None

    @property
    def warnings(self) -> dict[int, str]:
        if self._warnings is None:
            self._warnings = cue_suspicion(self.cues)
        return self._warnings

    def cue_at(self, position: int) -> int:
        # bisect_right skips lines whose normalized text is empty.
        return bisect.bisect_right(self.offsets, position) - 1

    def row(self, index: int) -> dict:
        cues = self.cues
        cue = cues[index]
        return {'start': cue.start, 'end': cue.end, 'text': cue.text,
                'context': ' / '.join(c.text for c in cues[max(0, index - 1):min(len(cues), index + 2)]),
                '_first': index}

    def find_literal(self, patterns: Iterable[str], window: int = 1) -> list[int]:
        """Lines where any pattern starts. A match may run over neighbouring lines
        as long as it fits in ``2*window+1`` consecutive lines (the old sliding window)."""
        span = 2 * max(0, int(window))
        joined = self.joined
        hits = set()
        for p in patterns:
            if not p:
                continue
            at = joined.find(p)
            while at >= 0:
                first = self.cue_at(at)
                if self.cue_at(at + len(p) - 1) - first <= span:
                    hits.add(first)
                at = joined.find(p, at + 1)
        return sorted(hits)

    def find_regex(self, regex: 're.Pattern[str]', window: int = 1) -> list[int]:
        """Regular expression over runs of ``2*window+1`` lines, each run starting at
        a line, so '^' means the start of a line. Empty matches are ignored."""
        size = 2 * max(0, int(window)) + 1
        n = len(self.cues)
        hits = set()
        for lo in range(n):
            if not self.norms[lo]:
                continue
            base = self.offsets[lo]
            text = self.joined[base:self.offsets[min(n, lo + size)]]
            for m in regex.finditer(text):
                if m.end() > m.start():
                    hits.add(self.cue_at(base + m.start()))
        return sorted(hits)


def compile_query_regex(query: str) -> 're.Pattern[str]':
    """User regex, matched against normalized text (NFKC, case-insensitive, no spaces).

    Full-width symbols become ASCII (｜ → |), and literal spaces are dropped because
    the searched text has none. Raises ValueError with a readable message.
    """
    pattern = ''.join(unicodedata.normalize('NFKC', query).split())
    if not pattern:
        raise ValueError('正規表現が空です')
    try:
        return re.compile(pattern, re.IGNORECASE)
    except re.error as exc:
        raise ValueError(f'正規表現の書き方が正しくありません：{exc}') from None


def search_cues(cues: list[Cue] | CueIndex, phrase: str, terms: list[dict], window: int = 1,
                regex: bool = False) -> list[dict]:
    """Include adjacent SRT segments so searches can cross a segment boundary.

    Results are ordered by line, one per line (the earliest line carrying the
    start of a match), each with its previous/next line as context.
    """
    index = cues if isinstance(cues, CueIndex) else CueIndex(list(cues))
    if regex:
        if not phrase.strip():
            return []
        found = index.find_regex(compile_query_regex(phrase), window)
    else:
        patterns = expansions(phrase, terms)
        if not patterns:
            return []
        found = index.find_literal(patterns, window)
    return [index.row(i) for i in found]


class SrtCache:
    """Parsed subtitles kept between searches; reread when mtime or size changes."""

    def __init__(self):
        self._items: dict[str, tuple[tuple[int, int], CueIndex]] = {}

    def get(self, path: Path) -> CueIndex:
        st = path.stat()
        key = os.path.normcase(str(path))
        stamp = (st.st_mtime_ns, st.st_size)
        item = self._items.get(key)
        if item is not None and item[0] == stamp:
            return item[1]
        index = CueIndex(read_srt(path))
        self._items[key] = (stamp, index)
        return index

    def forget(self, path: Path | None = None) -> None:
        if path is None:
            self._items.clear()
        else:
            self._items.pop(os.path.normcase(str(path)), None)

    def __len__(self):
        return len(self._items)


CSV_HEADER = ['作品', '話数 / ファイル名', '開始', '終了', 'セリフ', '前後のセリフ', '確認（疑わしい理由）', '動画のパス', 'BGM除去音声のパス']


def write_results_csv(path: Path | str, rows: Iterable[dict]) -> int:
    """Search results as CSV (UTF-8 with BOM so Excel opens Japanese correctly)."""
    import csv
    count = 0
    with open(path, 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f)
        w.writerow(CSV_HEADER)
        for x in rows:
            w.writerow([x.get('project_name', ''), x.get('episode', ''),
                        format_time(x['start'], True), format_time(x.get('end', x['start']), True),
                        x.get('text', ''), x.get('context', ''), x.get('suspect_reason', ''),
                        x.get('video', ''), x.get('audio', '')])
            count += 1
    return count


def save_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(tmp, path)


def load_json(path: Path, default: Any):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return default


class Store:
    def __init__(self, root: Path | None = None):
        self.root = root or data_dir()
        self.root.mkdir(parents=True, exist_ok=True)
        self.catalog_file = self.root / 'projects.json'
        self.config_file = self.root / 'settings.json'
        self.catalog = load_json(self.catalog_file, {'projects': [], 'current': ''})
        self.settings = load_json(self.config_file, {'exe': '', 'model': 'anime.ja', 'model_dir': '', 'player': '', 'ffmpeg': '', 'engine': 'anime_whisper'})
        self.settings.setdefault('engine', 'anime_whisper')
        self.project: dict | None = None
        self.project_id = ''
        self.srt_cache = SrtCache()
        if not self.catalog.get('projects'):
            self.create_project('サンプル作品', SAMPLE_TERMS)
        else:
            chosen = self.catalog.get('current') or self.catalog['projects'][0]['id']
            self.open_project(chosen)

    def project_dir(self, ident: str | None = None) -> Path:
        return self.root / 'works' / (ident or self.project_id)

    def create_project(self, name: str, terms: list[dict] | None = None):
        ident = uuid.uuid4().hex[:12]
        self.catalog['projects'].append({'id': ident, 'name': name})
        project = {'name': name, 'videos': [], 'terms': terms or []}
        save_json(self.project_dir(ident) / 'project.json', project)
        self.open_project(ident)
        return ident

    def open_project(self, ident: str):
        if not any(x['id'] == ident for x in self.catalog['projects']):
            raise ValueError('作品が存在しません')
        self.project_id = ident
        self.project = load_json(self.project_dir() / 'project.json', {'name': '作品', 'videos': [], 'terms': []})
        self.catalog['current'] = ident
        save_json(self.catalog_file, self.catalog)

    def save_project(self):
        if self.project is not None:
            save_json(self.project_dir() / 'project.json', self.project)

    def save_settings(self):
        save_json(self.config_file, self.settings)

    def rename_project(self, new_name: str):
        self.project['name'] = new_name
        for project in self.catalog['projects']:
            if project['id'] == self.project_id:
                project['name'] = new_name
        self.save_project()
        save_json(self.catalog_file, self.catalog)

    def add_paths(self, paths: Iterable[str | Path]) -> int:
        existing = {os.path.normcase(str(Path(item['path']).resolve())) for item in self.project['videos']}
        candidates = []
        for item in paths:
            p = Path(item)
            if p.is_dir():
                for parent, _dirs, files in os.walk(p):
                    for filename in files:
                        candidate = Path(parent) / filename
                        if candidate.suffix.lower() in VIDEO_EXTS:
                            candidates.append(candidate)
            elif p.is_file() and p.suffix.lower() in VIDEO_EXTS:
                candidates.append(p)
        added = 0
        for p in sorted(candidates, key=lambda x: str(x).casefold()):
            resolved = str(p.resolve())
            key = os.path.normcase(resolved)
            if key in existing:
                continue
            self.project['videos'].append({'path': resolved, 'status': '未処理'})
            existing.add(key)
            added += 1
        if added:
            self.save_project()
        return added

    def link_audio(self, paths: Iterable[str | Path]) -> tuple[list[dict], list[Path]]:
        """Attach separated-voice (BGM removed) audio to videos by file name.

        The subtitles stay shared: the audio is made from the same video, so the times match.
        Returns (videos that got audio, audio files that matched no video).
        """
        from clip_export import collect_audio, match_audio
        audio = collect_audio(paths)
        pairs = match_audio([v['path'] for v in self.project['videos']], audio)
        linked = []
        for video in self.project['videos']:
            if video['path'] in pairs:
                video['audio'] = pairs[video['path']]
                linked.append(video)
        if linked:
            self.save_project()
        used = {os.path.normcase(p) for p in pairs.values()}
        return linked, [a for a in audio if os.path.normcase(str(a)) not in used]

    def unlink_audio(self, videos: Iterable[dict]) -> int:
        count = 0
        for video in videos:
            if video.pop('audio', None):
                count += 1
        if count:
            self.save_project()
        return count

    def srt_path(self, video_path: str, project_id: str | None = None) -> Path:
        stem = re.sub(r'[<>:"/\\|?*]', '_', Path(video_path).stem)[:60]
        ident = hashlib.sha1(os.path.normcase(video_path).encode('utf-8')).hexdigest()[:12]
        return self.project_dir(project_id) / 'srt' / f'{stem}_{ident}.srt'

    def project_name(self, ident: str) -> str:
        return next((x['name'] for x in self.catalog['projects'] if x['id'] == ident), '')

    def project_data(self, ident: str | None) -> dict:
        """The open project itself, or another project's saved data (read only copy)."""
        if not ident or ident == self.project_id:
            return self.project
        return load_json(self.project_dir(ident) / 'project.json', {'name': self.project_name(ident), 'videos': [], 'terms': []})

    def import_srt(self, video: dict, selected_srt: Path):
        cues = read_srt(selected_srt)
        if not cues:
            raise ValueError('SRTの字幕データを読み取れませんでした')
        target = self.srt_path(video['path'])
        if selected_srt.resolve() != target.resolve():
            write_srt(target, cues)
        video['status'] = 'SRT取込済'
        self.save_project()

    def get_playback_adjustment(self, row: dict) -> float:
        # Rows from a multi-project search keep the adjustment of their own project.
        key = cue_identity(row['video'], row['start'], row['text'])
        project = self.project_data(row.get('project_id'))
        return float(project.get('playback_adjustments', {}).get(key, 0.))

    def set_playback_adjustment(self, row: dict, adjustment: float) -> None:
        key = cue_identity(row['video'], row['start'], row['text'])
        ident = row.get('project_id') or self.project_id
        project = self.project_data(ident)
        corrections = project.setdefault('playback_adjustments', {})
        value = max(-30., min(30., round(float(adjustment), 2)))
        if abs(value) < 0.001:
            corrections.pop(key, None)
        else:
            corrections[key] = value
        if project is self.project:
            self.save_project()
        else:
            save_json(self.project_dir(ident) / 'project.json', project)

    def results(self, phrase: str, limit: int | None = 5000, use_aliases: bool = True,
                project_ids: Iterable[str] | None = None, regex: bool = False) -> list[dict]:
        """Search lines of the open project, or of several projects (``project_ids``).

        Each project uses its own names/aliases. Parsed subtitles are cached and
        reread only when a file's modification time or size changes.
        Raises ValueError for an invalid regular expression.
        """
        if regex and phrase.strip():
            compile_query_regex(phrase)  # Report a bad pattern even if nothing is searched.
        idents = [self.project_id] if project_ids is None else list(dict.fromkeys(project_ids))
        rows = []
        for ident in idents:
            project = self.project_data(ident)
            name = project.get('name') or self.project_name(ident)
            terms = project.get('terms', []) if use_aliases else []
            for video in project.get('videos', []):
                srt = self.srt_path(video['path'], ident)
                try:
                    index = self.srt_cache.get(srt)
                except FileNotFoundError:
                    self.srt_cache.forget(srt)
                    continue
                except (OSError, ValueError, UnicodeError):
                    continue
                if not phrase.strip():
                    matching = [index.row(i) for i in range(len(index.cues))]
                else:
                    matching = search_cues(index, phrase, terms, regex=regex)
                warnings = index.warnings if matching else {}
                for r in matching:
                    reason = warnings.get(r.get('_first', -1), '')
                    rows.append({**r, 'video': video['path'], 'audio': video.get('audio', ''), 'srt': str(srt),
                                 'episode': Path(video['path']).stem,
                                 'project_id': ident, 'project_name': name,
                                 'suspect_reason': reason, 'suspect': bool(reason)})
                    if limit is not None and len(rows) >= limit:
                        return rows
        return rows


def find_engine() -> str:
    roots = [Path(os.environ.get('APPDATA', '')), Path(os.environ.get('LOCALAPPDATA', ''))]
    roots += [Path(os.environ.get('PROGRAMFILES', '')), Path(os.environ.get('PROGRAMFILES(X86)', ''))]
    specific_roots = []
    for r in roots:
        if not str(r) or str(r) == '.':
            continue
        for app in ('Subtitle Edit', 'SubtitleEdit', 'subtitleedit', 'Subtitle Edit 5', 'Subtitle Edit 4'):
            specific_roots.append(r / app)
    for r in specific_roots:
        for suffix in (
                'SpeechToText/Purfview-Faster-Whisper-XXL/faster-whisper-xxl.exe',
                'Data/SpeechToText/Purfview-Faster-Whisper-XXL/faster-whisper-xxl.exe'):
            found = r / suffix
            if found.is_file():
                return str(found)
    return ''


def find_model_root(exe: str) -> Path:
    return Path(exe).parent / '_models'


def find_ffmpeg(exe: str = '') -> str:
    from_path = shutil.which('ffmpeg')
    if from_path:
        return from_path
    if exe:
        root = Path(exe).parent
        candidates = [root / 'ffmpeg.exe', root.parent.parent / 'ffmpeg' / 'ffmpeg.exe', root.parent.parent / 'ffmpeg.exe']
        for p in candidates:
            if p.is_file():
                return str(p)
    return ''


def make_command(exe: str, video: str, model: str, model_dir: str, target_dir: Path, prompt: str) -> list[str]:
    cmd = [str(exe), str(video), '--language', 'ja', '--model', model,
           '--task', 'transcribe', '--output_format', 'srt', '--output_dir', str(target_dir), '--standard', '--beep_off']
    if model_dir:
        cmd.extend(['--model_dir', model_dir])
    if prompt.strip():
        cmd.extend(['--initial_prompt', prompt])
    return cmd


def locate_generated_srt(tempdir: Path, original: str) -> Path | None:
    all_srt = list(tempdir.rglob('*.srt'))
    matching = [p for p in all_srt if p.stem == Path(original).stem]
    if len(matching) == 1:
        return matching[0]
    if len(all_srt) == 1:
        return all_srt[0]
    return None
