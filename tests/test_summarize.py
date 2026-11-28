from jellyfin_mcp.media_info import QualityFilter, summarize_streams
from jellyfin_mcp.summarize import split_csv, summarize_item

STREAMS_4K_HDR = [
    {"Type": "Video", "Codec": "HEVC", "Width": 3840, "Height": 2160, "VideoRange": "HDR", "VideoRangeType": "HDR10"},
    {"Type": "Audio", "Codec": "eac3", "Channels": 6, "Language": "eng"},
    {"Type": "Audio", "Codec": "aac", "Channels": 2, "Language": "jpn"},
    {"Type": "Subtitle", "Language": "spa", "IsExternal": True},
]
STREAMS_1080_SDR = [
    {"Type": "Video", "Codec": "h264", "Width": 1920, "Height": 1080, "VideoRange": "SDR", "VideoRangeType": "SDR"},
    {"Type": "Audio", "Codec": "ac3", "Channels": 2, "Language": "eng"},
    {"Type": "Subtitle", "Language": "eng"},
]


def test_summarize_episode_keeps_specials_season_zero():
    s = summarize_item(
        {"Id": "e1", "Name": "Pilot", "Type": "Episode", "ParentIndexNumber": 0, "IndexNumber": 1,
         "SeriesName": "Show", "SeriesId": "s1", "PremiereDate": "2020-01-02T00:00:00Z"}
    )
    assert s["season"] == 0 and s["episode"] == 1
    assert s["series_id"] == "s1"
    assert s["air_date"] == "2020-01-02"


def test_summarize_season_and_track():
    assert summarize_item({"Id": "x", "Type": "Season", "IndexNumber": 0})["season_number"] == 0
    assert summarize_item({"Id": "x", "Type": "Audio", "IndexNumber": 4})["track"] == 4


def test_summarize_user_data_only_keeps_interesting_values():
    s = summarize_item(
        {"Id": "m1", "Name": "M", "UserData": {"Played": False, "PlayCount": 1, "IsFavorite": True,
                                               "PlayedPercentage": 42.123}}
    )
    assert s["user_data"] == {"favorite": True, "progress_percent": 42.1}
    assert "user_data" not in summarize_item({"Id": "m2", "UserData": {"Played": False}})


def test_summarize_marks_missing():
    assert summarize_item({"Id": "e", "LocationType": "Virtual"})["missing"] is True


def test_summarize_streams():
    assert summarize_streams(STREAMS_4K_HDR) == {
        "video": "3840x2160 hevc HDR10",
        "audio": ["eng 6ch eac3", "jpn 2ch aac"],
        "subtitles": ["spa (external)"],
    }


def test_quality_filter():
    assert QualityFilter(min_height=2160).matches(STREAMS_4K_HDR)
    assert not QualityFilter(min_height=2160).matches(STREAMS_1080_SDR)
    assert QualityFilter(max_height=1080, exclude_video_codecs=["hevc"]).matches(STREAMS_1080_SDR)
    assert QualityFilter(hdr=True).matches(STREAMS_4K_HDR)
    assert QualityFilter(hdr=False).matches(STREAMS_1080_SDR)
    assert QualityFilter(min_audio_channels=6).matches(STREAMS_4K_HDR)
    assert not QualityFilter(min_audio_channels=6).matches(STREAMS_1080_SDR)
    assert QualityFilter(audio_language="jpn").matches(STREAMS_4K_HDR)
    assert QualityFilter(missing_subtitle_language="eng").matches(STREAMS_4K_HDR)
    assert not QualityFilter(missing_subtitle_language="eng").matches(STREAMS_1080_SDR)
    assert QualityFilter(has_subtitle_language="spa", video_codecs=["hevc"]).matches(STREAMS_4K_HDR)


def test_split_csv():
    assert split_csv(" a, b,,c ") == ["a", "b", "c"]
    assert split_csv(None) == []
