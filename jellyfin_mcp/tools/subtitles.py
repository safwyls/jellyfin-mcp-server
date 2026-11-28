"""Subtitle search and download through Jellyfin's subtitle provider plugins."""

from __future__ import annotations

from typing import Any

from ..client import JellyfinClient, tool_error
from ..registry import ToolRegistrar


def _summarize_subtitle(s: dict) -> dict:
    out: dict[str, Any] = {"id": s.get("Id", ""), "name": s.get("Name", "")}
    for key, label in (
        ("ProviderName", "provider"),
        ("ThreeLetterISOLanguageName", "language"),
        ("Format", "format"),
        ("CommunityRating", "rating"),
        ("DownloadCount", "downloads"),
    ):
        if (value := s.get(key)) not in (None, ""):
            out[label] = value
    for key, label in (
        ("IsHashMatch", "exact_file_match"),
        ("Forced", "forced"),
        ("HearingImpaired", "hearing_impaired"),
        ("AiTranslated", "ai_translated"),
        ("MachineTranslated", "machine_translated"),
    ):
        if s.get(key):
            out[label] = True
    return out


def register(tool: ToolRegistrar, jf: JellyfinClient) -> None:
    @tool("read")
    async def search_subtitles(
        item_id: str,
        language: str = "eng",
        exact_match_only: bool = False,
        limit: int = 20,
    ) -> dict:
        """Search subtitle providers for a movie or episode.

        Needs a subtitle provider plugin (e.g. OpenSubtitles) installed and configured in
        Jellyfin; with none, results are always empty. Download one with download_subtitle.

        Args:
            item_id: The movie or episode ID.
            language: Three-letter language code, e.g. eng, spa, fre, ger, jpn (default eng).
            exact_match_only: Only results matched to this exact file (by hash).
            limit: Max results (default 20), best rated and most downloaded first.
        """
        if len(language) != 3:
            raise tool_error("language must be a three-letter code like eng, spa, fre, ger or jpn.")
        results = await jf.get(
            f"/Items/{item_id}/RemoteSearch/Subtitles/{language.lower()}",
            params={"isPerfectMatch": exact_match_only},
        ) or []
        results.sort(
            key=lambda s: (bool(s.get("IsHashMatch")), s.get("CommunityRating") or 0, s.get("DownloadCount") or 0),
            reverse=True,
        )
        out: dict[str, Any] = {
            "total_count": len(results),
            "subtitles": [_summarize_subtitle(s) for s in results[:limit]],
        }
        if not results:
            out["note"] = (
                "No results. Check that a subtitle provider plugin is installed and "
                "configured (Dashboard > Plugins), or try another language."
            )
        return out

    @tool("write", idempotent=True)
    async def download_subtitle(item_id: str, subtitle_id: str) -> str:
        """Download a subtitle found by search_subtitles and attach it to the item.

        Args:
            item_id: The movie or episode ID.
            subtitle_id: The subtitle's id from search_subtitles.
        """
        await jf.post(f"/Items/{item_id}/RemoteSearch/Subtitles/{subtitle_id}", timeout=60.0)
        return f"Subtitle {subtitle_id} downloaded for {item_id}. It appears in get_item_details once Jellyfin re-reads the item."
