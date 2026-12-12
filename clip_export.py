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


def aviutl_object(clips: list[dict], fps: float) -> str:
    """AviUtl2 object file with a 動画ファイル object per clip, placed one after another.

    The play position is a fixed start (移動無し), so the clip plays at normal speed even if
    the project's frame rate differs from `fps`; only the object length depends on it.
    """
    def body(prefix: str, clip: dict) -> list[str]:
        return [f'[{prefix}.0]', 'effect.name=動画ファイル', f'再生位置={max(0.0, clip["offset"]):.3f}',
                '再生速度=100.00', f'ファイル={clip["path"]}', 'トラック=0', 'ループ再生=0', '音声付き=1',
                'YUV=', 'fps調整=0',
                f'[{prefix}.1]', 'effect.name=映像再生', 'X=0.00', 'Y=0.00', 'Z=0.00', '拡大率=100.000',
                '透明度=0.00', '合成モード=通常', '音量=100.00', '左右=0.00']

    gap = round(CLIP_GAP * fps)
    lines: list[str] = []
    frame = 0
    for i, clip in enumerate(clips):
        count = max(1, round(clip['length'] * fps))
        span = f'frame={frame},{frame + count - 1}'
        if len(clips) == 1:
            lines += ['[Object]', span] + body('Object', clip)
        else:
            lines += [f'[{i}]', 'layer=0', span] + body(str(i), clip)
        frame += count + gap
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
        old = startup.read_text(encoding='utf-8-sig')
    except FileNotFoundError:
        old = ''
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
    with open(startup, 'w', encoding='utf-8', newline='') as f:
        f.write(new)
    return True
