"""Stand-ins for the bits of discord.py the voice logic uses."""

import asyncio
from types import SimpleNamespace

USER_ID = 7


class FakeClient:
    """Delivers voice_state_update events pushed with move()."""

    def __init__(self, channels):
        self.guilds = [SimpleNamespace(voice_channels=channels, stage_channels=[])]
        self.events = asyncio.Queue()
        self.closed = False

    async def wait_for(self, event, check):
        while True:
            update = await self.events.get()
            if check(*update):
                return update

    async def close(self):
        self.closed = True

    def move(self, before, after, user_id=USER_ID):
        """`user_id` goes from channel `before` to `after` (None: not in voice)."""
        if before is not None:
            before.voice_states.pop(user_id, None)
        if after is not None:
            after.voice_states[user_id] = object()
        self.events.put_nowait(
            (
                SimpleNamespace(id=user_id),
                SimpleNamespace(channel=before),
                SimpleNamespace(channel=after),
            )
        )


def channel(channel_id, name):
    return SimpleNamespace(id=channel_id, name=name, voice_states={})


def user():
    return SimpleNamespace(id=USER_ID, name="aaron")
