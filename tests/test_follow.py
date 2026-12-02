import asyncio

import pytest
from fakes import FakeClient, channel, user

from dap import voice


async def run_user_leaves(present_at_start, moves):
    """Run _user_leaves through `moves`; return whether it said to leave."""
    lounge, kitchen = channel(10, "Lounge"), channel(20, "Kitchen")
    channels = {"lounge": lounge, "kitchen": kitchen, None: None}
    if present_at_start:
        lounge.voice_states[user().id] = object()
    client = FakeClient([lounge, kitchen])

    class Voice:
        channel = lounge

    task = asyncio.create_task(voice._user_leaves(client, Voice(), user()))
    await asyncio.sleep(0)  # let it see who is in the channel before anyone moves
    for before, after, *who in moves:
        client.move(channels[before], channels[after], *who)
        await asyncio.sleep(0.01)
    leaves = task.done()
    task.cancel()
    return leaves


@pytest.mark.parametrize(
    ("present", "moves", "leaves"),
    [
        (True, [("lounge", "lounge"), ("lounge", None)], True),  # mutes, then hangs up
        (True, [("lounge", "kitchen")], True),  # moves elsewhere
        (True, [("lounge", None, 99)], False),  # someone else leaves
        (False, [("kitchen", None)], False),  # never in the bot's channel
        (False, [(None, "lounge"), ("lounge", None)], True),  # joins late, then leaves
    ],
)
def test_user_leaves(present, moves, leaves):
    assert asyncio.run(run_user_leaves(present, moves)) == leaves


def test_leave_when_records_the_reason_before_disconnecting():
    # Disconnecting ends the session at once, so the reason must already be there.
    ended = []
    seen_at_disconnect = []

    class Voice:
        async def disconnect(self):
            seen_at_disconnect.extend(ended)

    async def due():
        pass

    asyncio.run(voice._leave_when(Voice(), due(), voice.SessionEnd.CALL_MOVED, ended))
    assert seen_at_disconnect == [voice.SessionEnd.CALL_MOVED]
