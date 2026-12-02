"""
Parse raw MediaInfo text and release names into structured technical data.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass
class AudioTrack:
    codec: str = ""
    channels: str = ""
    language: str = ""
    bit_rate: str = ""
    title: str = ""
    default: bool = False
    forced: bool = False


@dataclass
class SubtitleTrack:
    codec: str = ""
    language: str = ""
    title: str = ""
    default: bool = False
    forced: bool = False


@dataclass
class VideoInfo:
    codec: str = ""
    bit_depth: str = ""
    width: int = 0
    height: int = 0
    frame_rate: str = ""
    hdr_format: str = ""
    color_primaries: str = ""
    transfer_characteristics: str = ""
    bit_rate: str = ""
    duration: str = ""


@dataclass
class MediaAnalysis:
    """Structured analysis of a torrent's technical characteristics."""
    # Source fields
    release_name: str = ""
    media_info_raw: str = ""

    # Parsed from MediaInfo
    video: VideoInfo = field(default_factory=VideoInfo)
    audio_tracks: list[AudioTrack] = field(default_factory=list)
    subtitle_tracks: list[SubtitleTrack] = field(default_factory=list)
    file_size: str = ""
    overall_bit_rate: str = ""
    duration: str = ""
    container: str = ""

    # Parsed from release name (fallback when MediaInfo is empty)
    name_resolution: str = ""
    name_source: str = ""
    name_codec: str = ""
    name_hdr: list[str] = field(default_factory=list)
    name_audio: list[str] = field(default_factory=list)
    name_edition: list[str] = field(default_factory=list)

    # Derived
    resolution: str = ""        # Best known resolution
    video_codec: str = ""       # Best known video codec
    hdr: str = ""               # HDR / HDR10 / HDR10+ / Dolby Vision / SDR
    audio_codecs: list[str] = field(default_factory=list)
    audio_languages: list[str] = field(default_factory=list)
    subtitle_languages: list[str] = field(default_factory=list)
    has_ukrainian_audio: bool = False
    has_ukrainian_subs: bool = False
    has_english_audio: bool = False
    multichannel: bool = False
    edition: str = ""           # Director's Cut, Extended, IMAX, etc.

    # Quality score (0-100)
    quality_score: int = 0

    @property
    def resolution_rank(self) -> int:
        ranks = {
            "480p": 1, "576p": 2, "720p": 3, "1080p": 4,
            "2160p": 5, "4320p": 6,
        }
        return ranks.get(self.resolution, 0)


def parse_media_info(raw: str, release_name: str = "") -> MediaAnalysis:
    """Parse raw MediaInfo text into structured analysis."""
    analysis = MediaAnalysis(release_name=release_name, media_info_raw=raw)

    if raw:
        _parse_video_section(raw, analysis)
        _parse_audio_sections(raw, analysis)
        _parse_subtitle_sections(raw, analysis)
        _parse_general_section(raw, analysis)

    # Always parse release name as fallback/supplement
    _parse_release_name(release_name, analysis)

    # Derive final values
    _derive_values(analysis)
    _calculate_quality_score(analysis)

    return analysis


def _parse_general_section(raw: str, a: MediaAnalysis):
    # Container format
    m = re.search(r"Format\s*:\s*(\S+)", raw)
    if m:
        a.container = m.group(1)
    m = re.search(r"File size\s*:\s*(.+)", raw)
    if m:
        a.file_size = m.group(1).strip()
    m = re.search(r"Overall bit rate\s*:\s*(.+)", raw)
    if m:
        a.overall_bit_rate = m.group(1).strip()
    m = re.search(r"Duration\s*:\s*(.+)", raw)
    if m:
        a.duration = m.group(1).strip()


def _parse_video_section(raw: str, a: MediaAnalysis):
    v = a.video
    m = re.search(r"Video\r?\n.*?Format\s*:\s*(\S+)", raw, re.DOTALL)
    if m:
        v.codec = m.group(1)
    m = re.search(r"Video\r?\n.*?Bit depth\s*:\s*(\S+)", raw, re.DOTALL)
    if m:
        v.bit_depth = m.group(1)
    m = re.search(r"Video\r?\n.*?Width\s*:\s*([\d\s]+)", raw, re.DOTALL)
    if m:
        v.width = int(m.group(1).replace(" ", ""))
    m = re.search(r"Video\r?\n.*?Height\s*:\s*([\d\s]+)", raw, re.DOTALL)
    if m:
        v.height = int(m.group(1).replace(" ", ""))
    m = re.search(r"Video\r?\n.*?Frame rate\s*:\s*(\S+)", raw, re.DOTALL)
    if m:
        v.frame_rate = m.group(1)
    m = re.search(r"Video\r?\n.*?HDR format\s*:\s*(.+)", raw, re.DOTALL)
    if m:
        v.hdr_format = m.group(1).strip()
    m = re.search(r"Video\r?\n.*?Color primaries\s*:\s*(.+)", raw, re.DOTALL)
    if m:
        v.color_primaries = m.group(1).strip()
    m = re.search(r"Video\r?\n.*?Transfer characteristics\s*:\s*(.+)", raw, re.DOTALL)
    if m:
        v.transfer_characteristics = m.group(1).strip()
    m = re.search(r"Video\r?\n.*?Bit rate\s*:\s*(.+)", raw, re.DOTALL)
    if m:
        v.bit_rate = m.group(1).strip()


def _parse_audio_sections(raw: str, a: MediaAnalysis):
    # Split by "Audio #N" or "Audio" sections
    audio_blocks = re.split(r"Audio #?\d*", raw)
    for block in audio_blocks[1:]:  # skip first (before any Audio section)
        track = AudioTrack()
        m = re.search(r"Format\s*:\s*(\S+)", block)
        if m:
            track.codec = m.group(1)
        m = re.search(r"Channel\(s\)\s*:\s*(\d+)", block)
        if m:
            track.channels = m.group(1)
        m = re.search(r"Language\s*:\s*(\S+)", block)
        if m:
            track.language = m.group(1)
        m = re.search(r"Bit rate\s*:\s*(.+)", block)
        if m:
            track.bit_rate = m.group(1).strip()
        m = re.search(r"Title\s*:\s*(.+)", block)
        if m:
            track.title = m.group(1).strip()
        if re.search(r"Default\s*:\s*Yes", block):
            track.default = True
        if re.search(r"Forced\s*:\s*Yes", block):
            track.forced = True
        if track.codec:
            a.audio_tracks.append(track)


def _parse_subtitle_sections(raw: str, a: MediaAnalysis):
    sub_blocks = re.split(r"Text #?\d*", raw)
    for block in sub_blocks[1:]:
        track = SubtitleTrack()
        m = re.search(r"Format\s*:\s*(\S+)", block)
        if m:
            track.codec = m.group(1)
        m = re.search(r"Language\s*:\s*(\S+)", block)
        if m:
            track.language = m.group(1)
        m = re.search(r"Title\s*:\s*(.+)", block)
        if m:
            track.title = m.group(1).strip()
        if re.search(r"Default\s*:\s*Yes", block):
            track.default = True
        if re.search(r"Forced\s*:\s*Yes", block):
            track.forced = True
        if track.codec or track.language:
            a.subtitle_tracks.append(track)


# --- Release name parsing ---

_RES_PATTERN = re.compile(
    r"\b(480p|576p|720p|1080[pi]|2160p|4320p|4K|8K|UHD)\b", re.IGNORECASE
)
_SOURCE_PATTERN = re.compile(
    r"\b(WEB-DL|WEBRip|WEB\s*Cap|BluRay|BDRip|BRRip|REMUX|UHD-BDRip|"
    r"HDRip|DVDRip|DVDScr|CAM|TS|TC|R5|SCR|WEBHD|PDTV|HDTV|CORE)\b",
    re.IGNORECASE,
)
_CODEC_PATTERN = re.compile(
    r"\b(x264|x265|h\.?264|h\.?265|HEVC|AVC|AV1|VP9|VC-1|DivX|XviD)\b",
    re.IGNORECASE,
)
_HDR_PATTERN = re.compile(
    r"(HDR10\+|HDR10|Dolby[.\s]*Vision|DoVi|DV|HDR|SDR|HLG)",
    re.IGNORECASE,
)
_AUDIO_PATTERN = re.compile(
    r"(Dolby\s*Atmos|TrueHD|DTS-HD[.\s]*MA|DTS-HD|DTS|Dolby\s*Digital\s*Plus|"
    r"E-AC-3|AC-3|DD\+|DDP|DD|AAC|FLAC|PCM|LPCM|Opus|MP3|Dolby\s*Digital)",
    re.IGNORECASE,
)
_EDITION_PATTERN = re.compile(
    r"\b(Director'?s?\s*Cut|Extended|Uncut|IMAX|Unrated|Remastered|"
    r"Hybrid|PROPER|REPACK|FINAL|Theatrical|Special\s*Edition|"
    r"Collector'?s?\s*Edition|Anniversary)\b",
    re.IGNORECASE,
)


def _parse_release_name(name: str, a: MediaAnalysis):
    if not name:
        return
    m = _RES_PATTERN.search(name)
    if m:
        res = m.group(1).lower().replace("4k", "2160p").replace("8k", "4320p").replace("uhd", "2160p")
        a.name_resolution = res

    m = _SOURCE_PATTERN.search(name)
    if m:
        a.name_source = m.group(1)

    m = _CODEC_PATTERN.search(name)
    if m:
        a.name_codec = m.group(1)

    for m in _HDR_PATTERN.finditer(name):
        tag = m.group(1).lower().replace(" ", "").replace(".", "")
        if tag not in a.name_hdr:
            a.name_hdr.append(tag)

    for m in _AUDIO_PATTERN.finditer(name):
        tag = m.group(1).strip().replace(".", " ")
        # Normalize spaces
        tag = re.sub(r"\s+", " ", tag).strip()
        if tag not in a.name_audio:
            a.name_audio.append(tag)

    for m in _EDITION_PATTERN.finditer(name):
        tag = m.group(1).strip()
        if tag not in a.name_edition:
            a.name_edition.append(tag)


def _derive_values(a: MediaAnalysis):
    # Resolution: prefer MediaInfo, fallback to name
    if a.video.width and a.video.height:
        if a.video.height >= 2160:
            a.resolution = "2160p"
        elif a.video.height >= 1080:
            a.resolution = "1080p"
        elif a.video.height >= 720:
            a.resolution = "720p"
        elif a.video.height >= 576:
            a.resolution = "576p"
        elif a.video.height >= 480:
            a.resolution = "480p"
    if not a.resolution and a.name_resolution:
        a.resolution = a.name_resolution

    # Video codec: prefer MediaInfo, fallback to name
    if a.video.codec:
        codec = a.video.codec.upper()
        if codec in ("HEVC", "V_MPEGH/ISO/HEVC"):
            a.video_codec = "HEVC/H.265"
        elif codec in ("AVC", "V_MPEG4/ISO/AVC"):
            a.video_codec = "H.264/AVC"
        elif codec == "AV1":
            a.video_codec = "AV1"
        else:
            a.video_codec = a.video.codec
    elif a.name_codec:
        c = a.name_codec.lower()
        if c in ("x265", "h265", "h.265", "hevc"):
            a.video_codec = "HEVC/H.265"
        elif c in ("x264", "h264", "h.264", "avc"):
            a.video_codec = "H.264/AVC"
        elif c == "av1":
            a.video_codec = "AV1"
        else:
            a.video_codec = a.name_codec

    # HDR: prefer MediaInfo, fallback to name
    if a.video.hdr_format:
        hf = a.video.hdr_format.lower()
        if "hdr10+" in hf:
            a.hdr = "HDR10+"
        elif "hdr10" in hf:
            a.hdr = "HDR10"
        elif "dolby vision" in hf or "dovi" in hf:
            a.hdr = "Dolby Vision"
        elif "hdr" in hf:
            a.hdr = "HDR"
        elif "bl" in hf:  # BL for Dolby Vision base layer
            a.hdr = "Dolby Vision"
    elif a.name_hdr:
        hdrs = [h.lower().replace("dolbyvision", "dv").replace("dovi", "dv") for h in a.name_hdr]
        if "hdr10+" in hdrs:
            a.hdr = "HDR10+"
        elif "dv" in hdrs and "hdr10" in hdrs:
            a.hdr = "DV+HDR10"
        elif "dv" in hdrs:
            a.hdr = "Dolby Vision"
        elif "hdr10" in hdrs:
            a.hdr = "HDR10"
        elif "hdr" in hdrs:
            a.hdr = "HDR"
        elif "sdr" in hdrs:
            a.hdr = "SDR"
    if not a.hdr:
        a.hdr = "SDR"

    # Audio codecs and languages from MediaInfo
    for track in a.audio_tracks:
        if track.codec and track.codec not in a.audio_codecs:
            a.audio_codecs.append(track.codec)
        lang = track.language.strip()
        if lang and lang not in a.audio_languages:
            a.audio_languages.append(lang)
        if int(track.channels or 0) > 2:
            a.multichannel = True

    # Fallback: detect audio codecs from release name
    if not a.audio_codecs and a.name_audio:
        a.audio_codecs = list(a.name_audio)

    # Fallback: detect multichannel from release name (e.g. 5.1, 7.1)
    if not a.multichannel:
        m = re.search(r"[.\s](\d)\.(\d)(?:[.\s]|$)", a.release_name)
        if m and int(m.group(1)) > 2:
            a.multichannel = True

    # Fallback: detect languages from release name
    if not a.audio_languages:
        for m in re.finditer(
            r"\b(UKR|UA|UK|ENG|EN|PL|RU|FR|DE|ES|IT|JA|KO|ZH|CN)\b",
            a.release_name, re.IGNORECASE
        ):
            tag = m.group(1).upper()
            lang_map = {
                "UKR": "Ukrainian", "UA": "Ukrainian", "UK": "Ukrainian",
                "ENG": "English", "EN": "English",
                "PL": "Polish", "RU": "Russian", "FR": "French",
                "DE": "German", "ES": "Spanish", "IT": "Italian",
                "JA": "Japanese", "KO": "Korean",
                "ZH": "Chinese", "CN": "Chinese",
            }
            lang = lang_map.get(tag)
            if lang and lang not in a.audio_languages:
                a.audio_languages.append(lang)

    # Fallback: detect subtitle languages from release name
    if not a.subtitle_languages:
        sub_match = re.search(
            r"\b(?:Sub|Subs|Subtitle)[\.\s]*(UKR|UA|UK|ENG|EN|PL|RU|FR|DE|ES)\b",
            a.release_name, re.IGNORECASE
        )
        if sub_match:
            tag = sub_match.group(1).upper()
            lang_map = {
                "UKR": "Ukrainian", "UA": "Ukrainian", "UK": "Ukrainian",
                "ENG": "English", "EN": "English",
            }
            lang = lang_map.get(tag)
            if lang:
                a.subtitle_languages.append(lang)

    # Subtitle languages
    for track in a.subtitle_tracks:
        lang = track.language.strip()
        if lang and lang not in a.subtitle_languages:
            a.subtitle_languages.append(lang)

    # Ukrainian/English detection
    a.has_ukrainian_audio = "Ukrainian" in a.audio_languages
    a.has_ukrainian_subs = "Ukrainian" in a.subtitle_languages
    a.has_english_audio = "English" in a.audio_languages

    # Edition
    if a.name_edition:
        a.edition = ", ".join(a.name_edition)


def _calculate_quality_score(a: MediaAnalysis):
    """Calculate a 0-100 quality score based on technical specs."""
    score = 0

    # Resolution (max 30)
    score += a.resolution_rank * 5  # 2160p = 25

    # HDR (max 20)
    hdr_scores = {
        "HDR10+": 20, "DV+HDR10": 20, "Dolby Vision": 18,
        "HDR10": 15, "HDR": 12, "SDR": 0,
    }
    score += hdr_scores.get(a.hdr, 0)

    # Source (max 15)
    source_scores = {
        "REMUX": 15, "BluRay": 12, "UHD-BDRip": 12, "WEB-DL": 10,
        "BDRip": 8, "WEBRip": 6, "HDRip": 4, "HDTV": 5,
    }
    score += source_scores.get(a.name_source, 5)

    # Codec (max 10)
    codec_scores = {"HEVC/H.265": 10, "AV1": 10, "AVC/H.264": 7}
    score += codec_scores.get(a.video_codec, 5)

    # Audio (max 15)
    best_audio = 0
    for ac in a.audio_codecs:
        ac_lower = ac.lower()
        if "truehd" in ac_lower or "dts-hd" in ac_lower:
            best_audio = max(best_audio, 15)
        elif "e-ac-3" in ac_lower or "atmos" in ac_lower:
            best_audio = max(best_audio, 12)
        elif "ac-3" in ac_lower or "dts" in ac_lower:
            best_audio = max(best_audio, 8)
        elif "flac" in ac_lower:
            best_audio = max(best_audio, 10)
        elif "aac" in ac_lower:
            best_audio = max(best_audio, 5)
    score += best_audio

    # Ukrainian audio bonus (max 5)
    if a.has_ukrainian_audio:
        score += 5

    # Multichannel bonus (max 5)
    if a.multichannel:
        score += 5

    a.quality_score = min(score, 100)
