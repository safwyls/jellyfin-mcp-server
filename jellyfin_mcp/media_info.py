"""Summaries of video/audio/subtitle streams, and the matching used by find_media_by_quality."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


def item_streams(item: dict) -> list[dict]:
    """Media streams for an item, from MediaStreams or the first MediaSource."""
    if streams := item.get("MediaStreams"):
        return streams
    for source in item.get("MediaSources") or []:
        if streams := source.get("MediaStreams"):
            return streams
    return []


def _lang(stream: dict) -> str:
    return (stream.get("Language") or "und").lower()


def _hdr_label(video: dict) -> str | None:
    range_type = video.get("VideoRangeType") or ""
    if range_type and range_type.upper() not in ("SDR", "UNKNOWN"):
        return range_type
    if (video.get("VideoRange") or "").upper() == "HDR":
        return "HDR"
    return None


def summarize_streams(streams: list[dict]) -> dict[str, Any]:
    """Compact description: {'video': '3840x2160 hevc HDR10', 'audio': [...], 'subtitles': [...]}."""
    out: dict[str, Any] = {}
    videos = [s for s in streams if s.get("Type") == "Video"]
    if videos:
        v = videos[0]
        parts = []
        if v.get("Width") and v.get("Height"):
            parts.append(f"{v['Width']}x{v['Height']}")
        if codec := v.get("Codec"):
            parts.append(codec.lower())
        if hdr := _hdr_label(v):
            parts.append(hdr)
        out["video"] = " ".join(parts) or "unknown"
    audio = [
        " ".join(
            p
            for p in (
                _lang(s),
                f"{s['Channels']}ch" if s.get("Channels") else "",
                (s.get("Codec") or "").lower(),
            )
            if p
        )
        for s in streams
        if s.get("Type") == "Audio"
    ]
    if audio:
        out["audio"] = audio
    subs = [
        _lang(s) + (" (external)" if s.get("IsExternal") else "") + (" (forced)" if s.get("IsForced") else "")
        for s in streams
        if s.get("Type") == "Subtitle"
    ]
    if subs:
        out["subtitles"] = subs
    return out


@dataclass
class QualityFilter:
    min_height: int | None = None
    max_height: int | None = None
    video_codecs: list[str] = field(default_factory=list)
    exclude_video_codecs: list[str] = field(default_factory=list)
    hdr: bool | None = None
    min_audio_channels: int | None = None
    audio_language: str | None = None
    has_subtitle_language: str | None = None
    missing_subtitle_language: str | None = None

    def matches(self, streams: list[dict]) -> bool:
        videos = [s for s in streams if s.get("Type") == "Video"]
        audio = [s for s in streams if s.get("Type") == "Audio"]
        sub_langs = {_lang(s) for s in streams if s.get("Type") == "Subtitle"}
        video = videos[0] if videos else {}
        height = video.get("Height") or 0
        codec = (video.get("Codec") or "").lower()

        if self.min_height is not None and height < self.min_height:
            return False
        if self.max_height is not None and (not height or height > self.max_height):
            return False
        if self.video_codecs and codec not in self.video_codecs:
            return False
        if self.exclude_video_codecs and codec in self.exclude_video_codecs:
            return False
        if self.hdr is not None and bool(_hdr_label(video)) != self.hdr:
            return False
        if self.min_audio_channels is not None and not any(
            (s.get("Channels") or 0) >= self.min_audio_channels for s in audio
        ):
            return False
        if self.audio_language and self.audio_language not in {_lang(s) for s in audio}:
            return False
        if self.has_subtitle_language and self.has_subtitle_language not in sub_langs:
            return False
        if self.missing_subtitle_language and self.missing_subtitle_language in sub_langs:
            return False
        return True
