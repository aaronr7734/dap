from dap.names import find_by_name
from dap.voice import partial_name_example, resolve_channel

ITEMS = ["General 2", "General", "Lounge"]


def test_exact_name_wins_over_a_longer_match():
    assert find_by_name("general", ITEMS, str) == "General"


def test_partial_name_matches_the_first_containing_item():
    assert find_by_name("gen", ITEMS, str) == "General 2"
    assert find_by_name("LOUNGE", ITEMS, str) == "Lounge"


def test_no_match():
    assert find_by_name("kitchen", ITEMS, str) is None


def test_partial_name_example():
    assert partial_name_example("Hailing Frequencies") == "Hailing"
    assert partial_name_example("Lounge") == "Lou"


def test_resolve_channel(config_dir):
    assert resolve_channel("123456789012345678") == (123456789012345678, None)
    assert resolve_channel("1") is None  # no cached list yet
    config_dir.joinpath("channels.json").write_text(
        '{"1": {"id": 111111111111, "name": "General 2"},'
        ' "2": {"id": 222222222222, "name": "General"}}'
    )
    assert resolve_channel("2") == (222222222222, "General")
    assert resolve_channel("general") == (222222222222, "General")
    assert resolve_channel("gen") == (111111111111, "General 2")
    assert resolve_channel("3") is None
    assert resolve_channel("kitchen") is None
