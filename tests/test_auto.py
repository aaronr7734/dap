import asyncio
from types import SimpleNamespace

import pytest
from fakes import FakeClient, channel, user

from dap import presence, voice


@pytest.fixture
def auto(monkeypatch):
    """auto_stream with fast timings, a controllable "Discord is in a call
    here" flag, and voice sessions that record joins instead of connecting."""
    in_call = {"here": False}
    events = []
    monkeypatch.setattr(presence, "discord_in_call", lambda: in_call["here"])
    monkeypatch.setattr(voice, "CALL_STARTED_SECONDS", 0.1)
    monkeypatch.setattr(voice, "CALL_ENDED_SECONDS", 0.2)
    monkeypatch.setattr(voice, "PRESENCE_POLL_SECONDS", 0.02)
    monkeypatch.setattr(voice, "FIRST_LOOK_SECONDS", 0.15)

    async def prepare(client):
        return True

    async def resolve(client, follow):
        return user()

    async def session(client, joined, device, followed, auto=False):
        events.append(f"joined {joined.name}")
        if session.outcome is not None:  # a kick or crash, set by the test
            outcome, session.outcome = session.outcome, None
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        left = asyncio.ensure_future(voice._next_channel_change(client, followed.id))
        ended = asyncio.ensure_future(voice._call_here(False, voice.CALL_ENDED_SECONDS))
        done, pending = await asyncio.wait({left, ended}, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        events.append(f"left {joined.name}")
        return voice.SessionEnd.USER_LEFT if left in done else voice.SessionEnd.CALL_MOVED

    session.outcome = None

    monkeypatch.setattr(voice, "_prepare", prepare)
    monkeypatch.setattr(voice, "_resolve_user", resolve)
    monkeypatch.setattr(voice, "_stream_session", session)
    return in_call, events, session


def run(scenario):
    async def main():
        lounge, kitchen = channel(10, "Lounge"), channel(20, "Kitchen")
        client = FakeClient([lounge, kitchen])
        task = asyncio.create_task(voice.auto_stream(client, SimpleNamespace(), "owner"))
        await scenario(client, lounge, kitchen)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return client

    return asyncio.run(main())


def test_joins_when_already_in_a_call_here_at_start(auto):
    in_call, events, _ = auto

    async def scenario(client, lounge, kitchen):
        lounge.voice_states[user().id] = object()
        in_call["here"] = True
        await asyncio.sleep(0.2)

    client = run(scenario)
    assert events == ["joined Lounge"]
    assert client.closed


def test_ignores_a_join_from_another_device(auto):
    _, events, _ = auto

    async def scenario(client, lounge, kitchen):
        client.move(None, lounge)
        await asyncio.sleep(0.4)

    run(scenario)
    assert events == []


def test_follows_a_call_moved_here_and_back_without_changing_channel(auto):
    in_call, events, _ = auto

    async def scenario(client, lounge, kitchen):
        client.move(None, lounge)  # joined from the phone
        await asyncio.sleep(0.3)
        in_call["here"] = True  # call moved to this computer
        await asyncio.sleep(0.2)
        in_call["here"] = False  # and back to the phone
        await asyncio.sleep(0.4)

    run(scenario)
    assert events == ["joined Lounge", "left Lounge"]


def test_ignores_a_brief_blip(auto):
    in_call, events, _ = auto

    async def scenario(client, lounge, kitchen):
        client.move(None, lounge)
        await asyncio.sleep(0.3)
        in_call["here"] = True
        await asyncio.sleep(0.03)
        in_call["here"] = False
        await asyncio.sleep(0.3)

    run(scenario)
    assert events == []


def test_follows_a_move_to_another_channel(auto):
    in_call, events, _ = auto

    async def scenario(client, lounge, kitchen):
        in_call["here"] = True
        client.move(None, lounge)
        await asyncio.sleep(0.2)
        client.move(lounge, kitchen)
        await asyncio.sleep(0.2)

    run(scenario)
    assert events == ["joined Lounge", "left Lounge", "joined Kitchen"]


@pytest.mark.parametrize("outcome", [voice.SessionEnd.STOPPED, RuntimeError("device gone")])
def test_does_not_rejoin_after_a_kick_or_failure_until_the_user_moves(auto, outcome):
    in_call, events, session = auto
    session.outcome = outcome

    async def scenario(client, lounge, kitchen):
        in_call["here"] = True
        client.move(None, lounge)
        await asyncio.sleep(0.4)  # long enough to rejoin if it were going to
        client.move(lounge, kitchen)
        await asyncio.sleep(0.2)

    run(scenario)
    assert events == ["joined Lounge", "joined Kitchen"]


@pytest.mark.parametrize("outcome", [voice.SessionEnd.STOPPED, RuntimeError("device gone")])
def test_rejoins_after_a_kick_when_the_call_leaves_and_comes_back(auto, outcome):
    in_call, events, session = auto
    session.outcome = outcome

    async def scenario(client, lounge, kitchen):
        in_call["here"] = True
        client.move(None, lounge)
        await asyncio.sleep(0.4)
        in_call["here"] = False  # moved to the phone
        await asyncio.sleep(0.4)
        in_call["here"] = True  # and back to this computer, same channel
        await asyncio.sleep(0.3)

    run(scenario)
    assert events == ["joined Lounge", "joined Lounge"]
