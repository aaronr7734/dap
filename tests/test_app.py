import asyncio

import pytest

from dap import app, audio, presence


@pytest.mark.parametrize(
    ("value", "expected"),
    [("owner", "owner"), ("OFF", None), (" Owner ", "owner"), ("123456789", 123456789)],
)
def test_parse_follow(value, expected):
    assert app.parse_follow(value) == expected


def test_parse_follow_rejects_nonsense():
    with pytest.raises(ValueError, match="owner"):
        app.parse_follow("bob")


def exit_status(argv, monkeypatch, config_dir):
    monkeypatch.setattr(presence, "is_supported", lambda: True)
    monkeypatch.setattr(audio, "find_device", lambda spec: object())
    args = app.build_parser().parse_args(argv)
    return asyncio.run(app.run_async(args))


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        ([], "-d (device) is required"),
        (["-c", "1"], "-d (device) is required"),
        (["-d", "1", "-f", "off"], "-f off needs a channel"),
        (["-c", "1", "-d", "1"], "No cached channel list"),
        (["-c", "1", "-d", "1", "-f", "bob"], "follow must be"),
    ],
)
def test_bad_arguments(argv, message, monkeypatch, config_dir, capsys):
    if argv and argv[-1] == "bob":
        config_dir.joinpath("channels.json").write_text('{"1": {"id": 1234, "name": "x"}}')
    assert exit_status(argv, monkeypatch, config_dir) == 1
    assert message in capsys.readouterr().out


def test_channel_required_where_auto_join_is_unsupported(monkeypatch, config_dir, capsys):
    monkeypatch.setattr(audio, "find_device", lambda spec: object())
    monkeypatch.setattr(presence, "is_supported", lambda: False)
    args = app.build_parser().parse_args(["-d", "1"])
    assert asyncio.run(app.run_async(args)) == 1
    assert "-c (channel) is required here" in capsys.readouterr().out
