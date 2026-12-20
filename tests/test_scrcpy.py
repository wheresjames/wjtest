"""mobile/scrcpy.py: the device's stream as the viewer gets it, and what input it may send."""

import struct

import pytest

from wjtest.mobile import scrcpy


def test_packets_become_a_session_or_frames():
    session = struct.pack(">III", 0x80000000, 576, 1280)
    assert scrcpy.frame(session, b"") == ("session", {"width": 576, "height": 1280})
    kind, v = scrcpy.frame(struct.pack(">QI", scrcpy.CONFIG, 3), b"sps")
    assert kind == "frame" and v == struct.pack(">BQ", 1, 0) + b"sps"                 # configuration: no pts
    kind, v = scrcpy.frame(struct.pack(">QI", scrcpy.KEY_FRAME | 12345, 2), b"kf")
    assert v == struct.pack(">BQ", 2, 12345) + b"kf"
    assert scrcpy.frame(struct.pack(">QI", 678, 1), b"d")[1] == struct.pack(">BQ", 0, 678) + b"d"


def test_only_whole_keys_touches_and_short_text_go_to_the_device():
    touch = struct.pack(">BBqiiHHHii", 2, 0, -2, 10, 20, 576, 1280, 0xFFFF, 0, 0)
    key = struct.pack(">BBiii", 0, 0, 3, 0, 0)
    assert len(touch) == 32 and scrcpy.input_ok(touch) and scrcpy.input_ok(key)
    assert scrcpy.input_ok(b"\x01" + struct.pack(">I", 2) + b"hi")
    assert not scrcpy.input_ok(touch[:-1]) and not scrcpy.input_ok(b"")
    assert not scrcpy.input_ok(b"\x01" + struct.pack(">I", 301) + b"x" * 301)      # too long
    assert not scrcpy.input_ok(b"\x09" + b"\0" * 13)                              # clipboard, panels, apps: never
    assert not scrcpy.input_ok(struct.pack(">BB", 12, 0))


def test_sound_packets_reach_the_viewer_as_the_screens_do():
    head = b"OpusHead\x01\x02\x38\x01\x80\xbb\x00\x00\x00\x00\x00"
    kind, v = scrcpy.frame(struct.pack(">QI", scrcpy.CONFIG, len(head)), head)
    assert kind == "frame" and v == struct.pack(">BQ", 1, 0) + head
    assert scrcpy.frame(struct.pack(">QI", 20000, 3), b"opu")[1] == struct.pack(">BQ", 0, 20000) + b"opu"


def test_a_device_that_cant_give_its_sound_says_why():
    scrcpy.audio_codec(b"opus")
    for codec, why in ((scrcpy.DISABLED, "Android 11"), (scrcpy.FAILED, "failed"), (b"\x00raw", "isn't Opus")):
        with pytest.raises(RuntimeError, match=why):
            scrcpy.audio_codec(codec)
