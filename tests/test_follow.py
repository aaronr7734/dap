import asyncio

import pytest
from fakes import FakeClient, channel, user

from dap import voice


async def run_leave_with(present_at_start, moves):
    """Run _leave_with through `moves`; return whether the bot disconnected."""
    lounge, kitchen = channel(10, "Lounge"), channel(20, "Kitchen")
    channels = {"lounge": lounge, "kitchen": kitchen, None: None}
    if present_at_start:
        lounge.voice_states[user().id] = object()
    client = FakeClient([lounge, kitchen])
    left = asyncio.Event()

    class Voice:
        channel = lounge

        async def disconnect(self):
            left.set()

    task = asyncio.create_task(voice._leave_with(client, Voice(), user()))
    await asyncio.sleep(0)  # let it see who is in the channel before anyone moves
    for before, after, *who in moves:
        client.move(channels[before], channels[after], *who)
        await asyncio.sleep(0.01)
    task.cancel()
    return left.is_set()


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
def test_leave_with(present, moves, leaves):
    assert asyncio.run(run_leave_with(present, moves)) == leaves
