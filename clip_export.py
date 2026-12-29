"""Clip hand-off files for REAPER and AviUtl2 (ExEdit2).

Nothing is cut or re-encoded: the generated files only point at the original media
with a start offset and a length, so the DAW / editor trims the original file.
"""
from __future__ import annotations

import os
import re
import subprocess
import time
import unicodedata
from pathlib import Path
from typing import Iterable

AUDIO_EXTS = {'.wav', '.flac', '.mp3', '.m4a', '.aac', '.ogg', '.opus', '.wv', '.aif', '.aiff'}
CLIP_GAP = 1.0  # seconds between clips when several lines are dragged at once

# REAPER source type per extension; anything else is opened through REAPER's video/media decoder.
_REAPER_SOURCE = {'.wav': 'WAVE', '.flac': 'FLAC', '.mp3': 'MP3', '.ogg': 'VORBIS', '.opus': 'OPUS',
                  '.wv': 'WAVPACK', '.aif': 'WAVE', '.aiff': 'WAVE'}


def _key(name: str) -> str:
    return unicodedata.normalize('NFKC', name).casefold().strip()


def collect_audio(paths: Iterable[str | Path]) -> list[Path]:
    """Audio files from dropped files/folders (folders are searched recursively)."""
    found = []
    for item in paths:
        p = Path(item)
        if p.is_dir():
            for parent, _dirs, files in os.walk(p):
                found += [Path(parent) / f for f in files if Path(f).suffix.lower() in AUDIO_EXTS]
        elif p.is_file() and p.suffix.lower() in AUDIO_EXTS:
            found.append(p)
    return sorted({str(p.resolve()): p.resolve() for p in found}.values(), key=lambda x: str(x).casefold())


# Accompaniment stems from separation tools (UVR, Demucs…) must never be taken for the voice.
_NOT_VOICE = re.compile(r'instrumental|(^|[^a-z])inst([^a-z]|$)|no[ _-]?vocals?|karaoke|accompaniment|bgm|伴奏|カラオケ')
_TOOL_PREFIX = re.compile(r'^\d+_')  # UVR names its output "1_<input>_(Vocals).wav"


def match_audio(video_paths: Iterable[str], audio_paths: Iterable[str | Path]) -> dict[str, str]:
    """Pair each video with the separated-voice file made from it, by file name.

    `第01話.mkv` matches `第01話.wav`, `第01話_vocals.wav`, `第01話 (Vocals).flac`, and UVR's
    `1_第01話_(Vocals).wav`. Accompaniment files (Instrumental, no_vocals, …) are skipped.
    When an audio name starts with several video names (第1話 / 第10話), the longest wins;
    each audio file is used once, and names without a tool prefix are preferred.
    """
    videos = [(v, _key(Path(v).stem)) for v in video_paths]
    result: dict[str, str] = {}
    used: set[str] = set()
    audios = []
    for a in audio_paths:
        akey = _key(Path(a).stem)
        if not _NOT_VOICE.search(akey):
            audios.append((str(a), akey, _TOOL_PREFIX.sub('', akey)))
    # Plain names before tool-prefixed ones; exact names before "video name + suffix";
    # longest video name first.
    for prefixed in (False, True):
        for exact in (True, False):
            for video, vkey in sorted(videos, key=lambda x: -len(x[1])):
                if video in result or not vkey:
                    continue
                for audio, akey, stripped in audios:
                    if audio in used:
                        continue
                    name = stripped if prefixed else akey
                    if prefixed and name == akey:
                        continue
                    if exact:
                        hit = name == vkey
                    else:
                        hit = (len(name) > len(vkey) and name.startswith(vkey)
                               and not name[len(vkey)].isdigit())
                    if hit:
                        result[video] = audio
                        used.add(audio)
                        break
    return result


def media_duration(ffmpeg: str, path: str | Path) -> float | None:
    """Duration in seconds from FFmpeg's banner, or None when it cannot be read."""
    if not ffmpeg or not Path(ffmpeg).is_file():
        return None
    try:
        done = subprocess.run([ffmpeg, '-hide_banner', '-i', str(path)], stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=30,
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r'Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)', done.stderr.decode('utf-8', 'replace'))
    if not m:
        return None
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))


def _q(text: str) -> str:
    """REAPER chunk string: double quotes cannot be escaped, so swap them out."""
    return '"' + text.replace('"', "'").replace('\r', ' ').replace('\n', ' ') + '"'


def reaper_track_template(clips: list[dict], track_name: str = 'AnimeLineFinder') -> str:
    """Track template with one item per clip. clips: {'path', 'offset', 'length', 'name'}.

    Dropping the file on REAPER inserts a new track; the items sit from 0 s (or the edit cursor) on,
    one after another. The helper script moves them to where they were dropped.
    """
    # The EXT mark lets the REAPER helper script (REAPER用/*.lua) move the items to the drop point.
    lines = ['<TRACK', f'  NAME {_q(track_name)}', '  <EXT', '    AnimeLineFinder drop', '  >']
    pos = 0.0
    for clip in clips:
        source = _REAPER_SOURCE.get(Path(clip['path']).suffix.lower(), 'VIDEO')
        lines += ['  <ITEM', f'    POSITION {pos:.6f}', f'    LENGTH {clip["length"]:.6f}',
                  f'    SOFFS {max(0.0, clip["offset"]):.6f}', f'    NAME {_q(clip.get("name", ""))}',
                  f'    <SOURCE {source}', f'      FILE {_q(str(clip["path"]))}', '    >', '  >']
        pos += clip['length'] + CLIP_GAP
    lines.append('>')
    return '\n'.join(lines) + '\n'


def media_streams(ffmpeg: str, path: str | Path) -> tuple[bool, bool] | None:
    """(has video, has audio) from FFmpeg's banner, or None when it cannot be read.

    Cover art (attached pic) is not counted as video. Results are remembered until the file changes.
    """
    if not ffmpeg or not Path(ffmpeg).is_file():
        return None
    try:
        stat = os.stat(path)
        key = (str(path), stat.st_size, stat.st_mtime_ns)
        if key in _streams_cache:
            return _streams_cache[key]
        done = subprocess.run([ffmpeg, '-hide_banner', '-i', str(path)], stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5,
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except (OSError, subprocess.SubprocessError):
        return None
    result = parse_streams(done.stderr.decode('utf-8', 'replace'))
    if result:
        _streams_cache[key] = result
    return result


_streams_cache: dict[tuple, tuple[bool, bool]] = {}


def parse_streams(banner: str) -> tuple[bool, bool] | None:
    """(has video, has audio) from the text of `ffmpeg -i`, or None when it lists neither."""
    kinds = [m.group(1) for m in re.finditer(r'^\s*Stream #\d+:\d+.*?: (Video|Audio): .*$', banner, re.M)
             if '(attached pic)' not in m.group(0)]
    return ('Video' in kinds, 'Audio' in kinds) if kinds else None


def aviutl_separate_setting(ini: Path | None = None) -> bool:
    """AviUtl2's "separate the audio when a video file is dropped" setting; True when unreadable.

    AviUtl2 does not apply it to dropped .object files, so the file itself has to be written that way.
    """
    ini = ini or Path(os.environ.get('ProgramData') or r'C:\ProgramData') / 'aviutl2' / 'aviutl2.ini'
    try:
        m = re.search(rb'^SeparateVideoAudio=(\d+)', ini.read_bytes(), re.M)
    except OSError:
        return True
    return m is None or m.group(1) != b'0'


def aviutl_object(clips: list[dict], fps: float, separate: bool = False) -> str:
    """AviUtl2 object file with the clips placed one after another.

    The play position is a fixed start (移動無し), so the clip plays at normal speed even if
    the project's frame rate differs from `fps`; only the object length depends on it.

    separate=False: one 動画ファイル + 映像再生 object per clip (picture and sound together).
    separate=True: the picture (動画ファイル + 標準描画, which is silent) on layer 0 and the sound
    (音声ファイル + 音声再生) on layer 1, the same pair AviUtl2 makes when it separates a video.
    Clips may carry 'has_video' / 'has_audio' (default: both, or sound only for audio files);
    a missing side gets no object.
    """
    def source(clip: dict) -> list[str]:
        return [f'再生位置={max(0.0, clip["offset"]):.3f}', '再生速度=100.00', f'ファイル={clip["path"]}',
                'トラック=0', 'ループ再生=0']

    def video(prefix: str, clip: dict, sound: bool = True) -> list[str]:
        return [f'[{prefix}.0]', 'effect.name=動画ファイル', *source(clip), f'音声付き={int(sound)}',
                'YUV=', 'fps調整=0',
                f'[{prefix}.1]', 'effect.name=' + ('標準描画' if separate and sound else '映像再生'),
                'X=0.00', 'Y=0.00', 'Z=0.00', '拡大率=100.000', '透明度=0.00', '合成モード=通常',
                *([] if separate and sound else ['音量=100.00', '左右=0.00'])]

    def silent_video(prefix: str, clip: dict) -> list[str]:
        return video(prefix, clip, False)

    def audio(prefix: str, clip: dict) -> list[str]:
        return [f'[{prefix}.0]', 'effect.name=音声ファイル', *source(clip),
                f'[{prefix}.1]', 'effect.name=音声再生', '音量=100.00', '左右=0.00']

    gap = round(CLIP_GAP * fps)
    objects = []  # (layer, frame range, body function, clip)
    frame = 0
    for clip in clips:
        count = max(1, round(clip['length'] * fps))
        span = f'frame={frame},{frame + count - 1}'
        if not separate:
            objects.append((0, span, video, clip))
        else:
            has_video = clip.get('has_video', Path(clip['path']).suffix.lower() not in AUDIO_EXTS)
            has_audio = clip.get('has_audio', True)
            if has_video:
                objects.append((0, span, video if has_audio else silent_video, clip))
            if has_audio or not has_video:
                objects.append((1, span, audio, clip))
        frame += count + gap
    if all(layer == 1 for layer, *_ in objects):  # sound only: start on the drop layer itself
        objects = [(0, *rest) for _layer, *rest in objects]
    lines: list[str] = []
    for i, (layer, span, body, clip) in enumerate(objects):
        if len(objects) == 1:
            lines += ['[Object]', span] + body('Object', clip)
        else:
            lines += [f'[{i}]', f'layer={layer}', span] + body(str(i), clip)
    return '\r\n'.join(lines) + '\r\n'


def safe_name(text: str, limit: int = 40) -> str:
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', text).strip(' .')
    return text[:limit] or 'clip'


def write_handoff(folder: Path, stem: str, ext: str, content: str, newline: str = '') -> Path:
    """Write a hand-off file; old ones (over a day) are removed so the folder stays small."""
    folder.mkdir(parents=True, exist_ok=True)
    now = time.time()
    for old in folder.iterdir():
        try:
            if old.is_file() and now - old.stat().st_mtime > 86400:
                old.unlink()
        except OSError:
            pass
    target = folder / f'{safe_name(stem)}{ext}'
    with open(target, 'w', encoding='utf-8', newline=newline) as f:
        f.write(content)
    return target


# --- REAPER autostart of the drop-position helper script -------------------------------------
REAPER_SCRIPT_NAME = 'AnimeLineFinder_ドロップ位置に配置.lua'
_STARTUP_MARK = '-- AnimeLineFinder: ドロップ位置に配置（AnimeLineFinderの設定で登録・解除します）'


def reaper_resource_dir(custom: str = '') -> Path | None:
    """REAPER's resource folder (holds reaper.ini and Scripts). Portable installs need `custom`."""
    candidates = [Path(custom)] if custom else []
    if os.environ.get('APPDATA'):
        candidates.append(Path(os.environ['APPDATA']) / 'REAPER')
    candidates.append(Path.home() / 'Library' / 'Application Support' / 'REAPER')
    candidates.append(Path.home() / '.config' / 'REAPER')
    for folder in candidates:
        if (folder / 'reaper.ini').is_file():
            return folder
    return None


def _lua_long_string(text: str) -> str:
    level = 0
    while f']{"=" * level}]' in text:
        level += 1
    eq = '=' * level
    return f'[{eq}[{text}]{eq}]'


def _is_our_line(line: str) -> bool:
    return REAPER_SCRIPT_NAME in line or 'AnimeLineFinder: ドロップ位置に配置' in line \
        or 'AnimeLineFinder: ドラッグしたセリフをドロップ位置に配置' in line


def reaper_autostart_registered(resource_dir: Path, script: Path) -> bool:
    startup = resource_dir / 'Scripts' / '__startup.lua'
    try:
        text = startup.read_text(encoding='utf-8-sig')
    except OSError:
        return False
    return f'dofile({_lua_long_string(str(script))})' in text


def set_reaper_autostart(resource_dir: Path, script: Path, enabled: bool) -> bool:
    """Add or remove our line in REAPER's Scripts/__startup.lua; other lines are kept as they are.

    The line always points at the current script path, so moving the AnimeLineFinder folder
    is repaired the next time this runs. Returns True when the file was changed.
    """
    startup = resource_dir / 'Scripts' / '__startup.lua'
    try:
        raw = startup.read_bytes()
    except FileNotFoundError:
        raw = b''
    # Decode without newline translation: read_text() turned CRLF into LF, so the whole
    # file used to be rewritten with LF on every change. Keep its line ends and BOM.
    bom = raw.startswith(b'\xef\xbb\xbf')
    old = raw.decode('utf-8-sig', errors='surrogateescape')
    newline = '\r\n' if '\r\n' in old else '\n'
    lines = [l for l in old.splitlines() if not _is_our_line(l)]
    while lines and not lines[-1].strip():
        lines.pop()
    if enabled:
        if lines:
            lines.append('')
        lines += [_STARTUP_MARK, f'dofile({_lua_long_string(str(script))})']
    new = newline.join(lines) + (newline if lines else '')
    if new == old:
        return False
    startup.parent.mkdir(parents=True, exist_ok=True)
    with open(startup, 'w', encoding='utf-8-sig' if bom else 'utf-8', newline='', errors='surrogateescape') as f:
        f.write(new)
    return True
