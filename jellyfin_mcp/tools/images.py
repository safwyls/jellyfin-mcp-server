"""Item artwork: list provider images and set an image from a URL."""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import urlparse

from fastmcp.exceptions import ToolError

from ..client import JellyfinClient, tool_error
from ..registry import ToolRegistrar

# Image types these tools accept (Jellyfin's ImageType enum, minus Chapter, Profile and
# Screenshot, which aren't set this way).
IMAGE_TYPES = ("Primary", "Backdrop", "Logo", "Thumb", "Banner", "Art", "Disc", "Box", "BoxRear", "Menu")
# Common names for the same thing, so "poster" or "fanart" work too.
_ALIASES = {"poster": "Primary", "cover": "Primary", "fanart": "Backdrop", "background": "Backdrop",
            "clearlogo": "Logo", "clearart": "Art"}
# Types an item can hold several of. Jellyfin adds a downloaded one instead of replacing.
_MULTI_IMAGE_TYPES = {"Backdrop"}


def normalize_image_type(value: str) -> str:
    wanted = (value or "").strip().lower()
    match = next((t for t in IMAGE_TYPES if t.lower() == wanted), None) or _ALIASES.get(wanted)
    if not match:
        raise tool_error(f"Unknown image_type '{value}'. Use one of: {', '.join(IMAGE_TYPES)}.")
    return match


def _image_count(item: dict, image_type: str) -> int:
    if image_type == "Backdrop":
        return len(item.get("BackdropImageTags") or [])
    return 1 if image_type in (item.get("ImageTags") or {}) else 0


def _summarize_remote_image(image: dict) -> dict:
    out: dict[str, Any] = {"url": image.get("Url", "")}
    for key, name in (("ThumbnailUrl", "thumbnail_url"), ("ProviderName", "provider"), ("Width", "width"),
                      ("Height", "height"), ("Language", "language"), ("CommunityRating", "rating"),
                      ("VoteCount", "votes")):
        if image.get(key) not in (None, ""):
            out[name] = image[key]
    return out


def register(tool: ToolRegistrar, jf: JellyfinClient) -> None:
    @tool("read")
    async def list_remote_images(
        item_id: str,
        image_type: str = "Primary",
        limit: int = 20,
        provider: str | None = None,
        include_all_languages: bool = False,
    ) -> dict:
        """List artwork that metadata providers (TMDB, Fanart.tv, ...) offer for an item.

        Pass a result's url to set_item_image. Items without a provider match, such as a
        hand-made collection, usually have none; find a direct image URL elsewhere instead.

        Args:
            item_id: The movie, series, collection, album, ... to find artwork for.
            image_type: Primary (poster, default), Backdrop, Logo, Thumb, Banner, Art, Disc, Box, BoxRear or Menu.
            limit: Max images to return (default 20).
            provider: Only this provider's images, e.g. "TheMovieDb" (see `providers` in the result).
            include_all_languages: Include images in every language, not just the server's.
        """
        image_type = normalize_image_type(image_type)
        item = await jf.get_item(item_id)
        params: dict[str, Any] = {"type": image_type, "limit": limit, "includeAllLanguages": include_all_languages}
        if provider:
            params["providerName"] = provider
        # The RemoteImages routes take no userId (Jellyfin 12.4 OpenAPI spec); the
        # get_item call above is the user-scoped check that the item exists.
        data = await jf.get(f"/Items/{item_id}/RemoteImages", params=params) or {}
        images = [_summarize_remote_image(i) for i in data.get("Images") or []]
        result: dict[str, Any] = {
            "item": {"id": item_id, "name": item.get("Name", ""), "type": item.get("Type", "")},
            "image_type": image_type,
            "total_count": data.get("TotalRecordCount", len(images)),
            "providers": data.get("Providers") or [],
            "images": images,
        }
        if not images:
            result["note"] = (
                "No provider artwork for this item and type. Find a direct image URL "
                "(ending in .jpg, .png or .webp) and pass it to set_item_image."
            )
        return result

    # Destructive: for every type except Backdrop the download replaces the item's current
    # image, and the old file is gone. Not idempotent: each Backdrop call adds another backdrop.
    @tool("write", destructive=True)
    async def set_item_image(item_id: str, image_url: str, image_type: str = "Primary") -> dict:
        """Set an item's poster, backdrop, logo or other artwork from an image URL.

        The Jellyfin server downloads the image itself, so the URL must be reachable from
        the server and point straight at an image file. Use it for collections and other
        items that providers have no artwork for, or to swap in a better poster. Replaces
        the current image of that type; a Backdrop is added alongside existing ones.

        Args:
            item_id: The movie, series, collection, album, ... to set the image on.
            image_url: Direct http(s) link to the image (from list_remote_images or elsewhere).
            image_type: Primary (poster, default), Backdrop, Logo, Thumb, Banner, Art, Disc, Box, BoxRear or Menu.
        """
        image_url = (image_url or "").strip()
        parsed = urlparse(image_url)
        if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
            raise tool_error(f"image_url must be an http:// or https:// link to an image, got '{image_url}'.")
        image_type = normalize_image_type(image_type)

        item = await jf.get_item(item_id)
        before = _image_count(item, image_type)

        try:
            await jf.post(
                f"/Items/{item_id}/RemoteImages/Download",
                params={"type": image_type, "imageUrl": image_url},
                timeout=60.0,
            )
        except ToolError as e:
            # The cause is already logged by the client; add the likely fix without logging twice.
            raise ToolError(
                f"{e} Jellyfin couldn't save the image. Check that the URL opens an image file "
                "directly (not a web page) and that the Jellyfin server can reach it.",
                log_level=logging.DEBUG,
            ) from e

        updated = await jf.get_item(item_id)
        after = _image_count(updated, image_type)
        result: dict[str, Any] = {
            "id": item_id,
            "name": updated.get("Name", item.get("Name", "")),
            "type": updated.get("Type", item.get("Type", "")),
            "image_type": image_type,
            "image_url": image_url,
        }
        if image_type in _MULTI_IMAGE_TYPES:
            result["backdrop_count"] = after
        else:
            result["replaced_existing"] = before > 0
        if after == 0 or (image_type in _MULTI_IMAGE_TYPES and after <= before):
            result["warning"] = (
                "Jellyfin accepted the request but the item doesn't show the new image yet. "
                "Check it with get_item_details in a moment, or try another URL."
            )
        return result
