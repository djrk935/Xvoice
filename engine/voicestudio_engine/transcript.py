"""Transcript export formats. segment = {"start": float, "end": float, "text": str}."""
import html


def clean(segments):
    """Segments with whitespace collapsed (a blank line would end an SRT/VTT cue early); empty ones dropped."""
    out = [dict(s, text=" ".join(s["text"].split())) for s in segments]
    return [s for s in out if s["text"]]


def _ts(seconds, sep):
    ms = round(max(0.0, seconds) * 1000)  # whole milliseconds first, so a carry can't print ",1000" or ":60"
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}{sep}{ms:03d}"


def to_txt(segments):
    return "".join(s["text"] + "\n" for s in clean(segments))


def to_srt(segments):
    return "".join(f"{i}\n{_ts(s['start'], ',')} --> {_ts(s['end'], ',')}\n{s['text']}\n\n"
                   for i, s in enumerate(clean(segments), 1))


def to_vtt(segments):
    # cue text may not hold a bare & or <; escaping > also keeps "-->" out of it
    return "WEBVTT\n\n" + "".join(f"{_ts(s['start'], '.')} --> {_ts(s['end'], '.')}\n{html.escape(s['text'], quote=False)}\n\n"
                                  for s in clean(segments))
