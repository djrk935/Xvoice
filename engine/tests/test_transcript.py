from voicestudio_engine.transcript import to_srt, to_txt, to_vtt

SEGS = [{"start": 0.0, "end": 2.5, "text": " Hello there. "},
        {"start": 2.5, "end": 3.0, "text": "   "},
        {"start": 3.04, "end": 5.0, "text": "General Kenobi!"}]


def test_txt_is_stripped_texts_one_per_line():
    assert to_txt(SEGS) == "Hello there.\nGeneral Kenobi!\n"


def test_srt_numbers_cues_from_one_and_drops_empty_segments():
    assert to_srt(SEGS) == ("1\n00:00:00,000 --> 00:00:02,500\nHello there.\n\n"
                            "2\n00:00:03,040 --> 00:00:05,000\nGeneral Kenobi!\n\n")


def test_vtt_has_header_and_dot_millis():
    assert to_vtt(SEGS) == ("WEBVTT\n\n"
                            "00:00:00.000 --> 00:00:02.500\nHello there.\n\n"
                            "00:00:03.040 --> 00:00:05.000\nGeneral Kenobi!\n\n")


def test_hour_long_timestamps():
    seg = [{"start": 3725.5, "end": 36000 + 59 * 60 + 59.999, "text": "late"}]
    assert "01:02:05,500 --> 10:59:59,999" in to_srt(seg)
    assert "01:02:05.500 --> 10:59:59.999" in to_vtt(seg)


def test_rounding_carries_into_seconds_minutes_and_hours():
    # 3661.9996 s rounds to 3662.000 s: the carry must reach the seconds, never print ",1000" or ":60"
    seg = [{"start": 3661.9996, "end": 3599.9999, "text": "carry"}]
    assert "01:01:02,000 --> 01:00:00,000" in to_srt(seg)
    assert "01:01:02.000 --> 01:00:00.000" in to_vtt(seg)


def test_blank_lines_inside_a_text_cannot_split_a_cue():
    seg = [{"start": 0, "end": 1, "text": "one\n\ntwo"}]
    assert to_srt(seg) == "1\n00:00:00,000 --> 00:00:01,000\none two\n\n"


def test_no_segments():
    assert (to_txt([]), to_srt([]), to_vtt([])) == ("", "", "WEBVTT\n\n")


def test_vtt_escapes_cue_text():
    # WebVTT cue text may not hold a bare & or <, and "-->" would end the cue line
    vtt = to_vtt([{"start": 0.0, "end": 1.0, "text": "Q&A on <b>R&D</b> -> next"}])
    assert "\nQ&amp;A on &lt;b&gt;R&amp;D&lt;/b&gt; -&gt; next\n" in vtt
