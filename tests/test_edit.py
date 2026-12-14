from cutscript import edit


def W(*spec):
    """W(("hello",0,0.5), ("um",0.6,0.8,True), ...)"""
    return [{"w": t[0], "s": t[1], "e": t[2], "del": bool(t[3]) if len(t) > 3 else False} for t in spec]


def test_nothing_deleted_keeps_everything():
    words = W(("a", 1, 2), ("b", 2.2, 3))
    assert edit.keep_segments(words, 10, pad=0.1) == [(0.0, 10.0)]


def test_delete_middle_word_cuts_its_span():
    words = W(("a", 1, 2), ("um", 2.5, 3, True), ("b", 3.5, 4))
    assert edit.keep_segments(words, 5, pad=0.1) == [(0.0, 2.1), (3.4, 5.0)]


def test_delete_first_and_last():
    words = W(("x", 0.5, 1, True), ("a", 2, 3), ("y", 4, 5, True))
    assert edit.keep_segments(words, 6, pad=0.1) == [(1.9, 3.1)]


def test_all_deleted_is_empty():
    assert edit.keep_segments(W(("a", 0, 1, True)), 2) == []


def test_no_words_keeps_media():
    assert edit.keep_segments([], 3) == [(0.0, 3.0)]


def test_silence_shortening():
    words = W(("a", 0, 1), ("b", 4, 5))
    assert edit.keep_segments(words, 5, pad=0.1, max_silence=1.0) == [(0.0, 1.1), (3.9, 5.0)]
    assert edit.keep_segments(words, 5, pad=0.1, max_silence=5.0) == [(0.0, 5.0)]


def test_tiny_gap_with_deleted_word_is_not_split():
    # deleted word shorter than the padding: nothing meaningful to cut
    words = W(("a", 0, 1), ("x", 1.02, 1.08, True), ("b", 1.1, 2))
    assert edit.keep_segments(words, 2, pad=0.1) == [(0.0, 2.0)]


def test_filler_detection():
    assert edit.is_filler("Um,") and edit.is_filler("uh...") and edit.is_filler("Ээ")
    assert not edit.is_filler("like") and not edit.is_filler("umbrella")


def test_output_time_mapping_and_srt():
    words = W(("Hello", 1, 1.5), ("um", 2, 2.4, True), ("world.", 3, 3.5))
    segs = edit.keep_segments(words, 4, pad=0.1)
    assert edit.to_output_time(1.0, segs) == 1.0
    assert edit.to_output_time(2.2, segs) is None           # cut
    caps = edit.captions(words, segs)
    assert [c[2] for c in caps] == ["Hello world."]
    out = edit.srt(caps)
    assert out.startswith("1\n00:00:01,000 --> 00:00:02,")
