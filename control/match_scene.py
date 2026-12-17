"""Choose an existing original Bar 1300X scene from native stream metadata."""

_WIRED_STREAM_SOURCES = {
    "HDMI1": "com.harman.HDMI",
    "HDMI2": "com.harman.HDMI2",
    "HDMI3": "com.harman.HDMI3",
    "TV": "com.harman.TV",
}


def recommend(source, info, is_atmos=False):
    """Return Music for verified wired stereo PCM, otherwise use the source default."""
    event_source = _WIRED_STREAM_SOURCES.get(source) if type(source) is str else None
    if event_source is None:
        return "music"
    if type(info) is not dict or is_atmos is not False:
        return "movie"

    channels = info.get("channels")
    if (
        info.get("source") == event_source
        and info.get("codec_type") == "PCM"
        and info.get("proc_type") == ""
        and type(channels) is int
        and channels == 2
    ):
        return "music"
    return "movie"
