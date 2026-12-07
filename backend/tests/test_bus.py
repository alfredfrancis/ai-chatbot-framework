"""The Redis bus: two instances in one process stand in for two app processes."""

from __future__ import annotations

import asyncio
import contextlib
import uuid

import pytest
import redis

from acf import bus


@contextlib.asynccontextmanager
async def two_buses(redis_url: str, ttl: float = 1.0):
    prefix = f"acf-test-{uuid.uuid4().hex[:8]}"
    a, b = bus.RedisBus(redis_url, prefix, ttl), bus.RedisBus(redis_url, prefix, ttl)
    await a.start()
    await b.start()
    try:
        yield a, b
    finally:
        for x in (a, b):
            with contextlib.suppress(Exception):
                await x.close()


def crash(x: bus.RedisBus) -> None:
    """Stop refreshing without releasing anything, like a process that was killed."""
    for task in list(x._tasks):
        task.cancel()
    x._held.clear()


async def test_one_run_per_chat_across_processes(redis_url):
    async with two_buses(redis_url) as (a, b):
        assert await a.claim(1, "run-a")
        assert not await b.claim(1, "run-b")
        assert await b.owner(1) == "run-a"
        await b.release(1, "run-a")  # only the holder releases
        assert await a.owner(1) == "run-a"
        await a.release(1, "run-a")
        assert await b.claim(1, "run-b") and await a.owner(1) == "run-b"


async def test_a_held_lease_outlives_its_ttl_while_refreshed(redis_url):
    async with two_buses(redis_url, ttl=0.6) as (a, b):
        assert await a.claim(2, "run-a")
        await asyncio.sleep(1.5)  # 2.5 TTLs: the heartbeat keeps it
        assert await b.owner(2) == "run-a" and not await b.claim(2, "run-b")


async def test_a_dead_process_frees_its_chats_locks_and_jobs(redis_url):
    async with two_buses(redis_url, ttl=0.6) as (a, b):
        assert await a.claim(3, "run-a") and await a.lock("task:9")
        await a.add_job(3, "bg-1")
        assert await b.jobs(3) == {"bg-1"} and not await b.lock("task:9")
        crash(a)
        await asyncio.sleep(1.0)
        assert await b.owner(3) is None and await b.claim(3, "run-b")
        assert await b.lock("task:9")
        assert await b.jobs(3) == set()


async def test_a_lease_released_while_the_heartbeat_takes_it_back_stays_free(redis_url, monkeypatch):
    """The lease expired while this process was cut off; the heartbeat takes it back, and the run ends
    while that SET is on its way. No one holds the lease, so no one may find it taken."""
    async with two_buses(redis_url, ttl=3) as (a, b):
        assert await a.claim(5, "run-a")
        await a.r.delete(a.k("lease", 5))
        real_set = a.r.set

        async def run_ends_meanwhile(key, value, **kw):
            if key == a.k("lease", 5):
                await a.release(5, "run-a")
            return await real_set(key, value, **kw)

        monkeypatch.setattr(a.r, "set", run_ends_meanwhile)
        await asyncio.sleep(1.5)  # one beat
        assert await b.owner(5) is None
        assert await b.claim(5, "run-b")


@pytest.mark.parametrize("take_back", ["lands-last", "lands-first"])
@pytest.mark.parametrize("kind", ["lock", "lease"])
async def test_a_key_taken_again_while_the_heartbeat_takes_it_back_stays_held(redis_url, monkeypatch, kind, take_back):
    """The key expired while this process was cut off. While the heartbeat's take-back is on its way, the
    holder lets go and takes it again: a task's next run, or a run looking for messages that came meanwhile
    (`Run.run` releases its chat and claims it again). The key is held: the heartbeat must keep it."""
    async with two_buses(redis_url, ttl=0.6) as (a, b):
        if kind == "lock":
            key, take, let_go, b_takes = (
                a.k("lock", "task:1"),
                lambda: a.lock("task:1"),
                lambda: a.unlock("task:1"),
                lambda: b.lock("task:1"),
            )
        else:
            key, take, let_go, b_takes = (
                a.k("lease", 1),
                lambda: a.claim(1, "run-a"),
                lambda: a.release(1, "run-a"),
                lambda: b.claim(1, "run-b"),
            )
        lost: list[dict] = []
        monkeypatch.setitem(bus._handlers, "lost", lambda msg: lost.append(msg))
        assert await take()
        await a.r.delete(key)
        real_set, armed = a.r.set, [True]

        async def taken_again_meanwhile(k, v, **kw):
            if k != key or not armed:
                return await real_set(k, v, **kw)
            armed.clear()
            if take_back == "lands-first":
                taken = await real_set(k, v, **kw)
            await let_go()
            assert await take()
            return taken if take_back == "lands-first" else await real_set(k, v, **kw)

        monkeypatch.setattr(a.r, "set", taken_again_meanwhile)
        await asyncio.sleep(1.0)  # the take-back, then more than a TTL of beats
        assert not armed and not lost
        assert key in a._held and await a.r.get(key) == a._held[key]
        assert not await b_takes()
        await let_go()
        assert await b_takes()


async def test_a_lease_let_go_while_the_heartbeat_checks_it_is_not_reported_lost(redis_url, monkeypatch):
    """The take-back fails because the run took its chat again; while the heartbeat reads who holds it, the
    run lets go and another process's run claims the chat. This process no longer holds it: no "lost"."""
    async with two_buses(redis_url, ttl=0.6) as (a, b):
        key = a.k("lease", 1)
        lost: list[dict] = []
        monkeypatch.setitem(bus._handlers, "lost", lambda msg: lost.append(msg))
        assert await a.claim(1, "run-a")
        await a.r.delete(key)
        real_set, real_get, armed = a.r.set, a.r.get, [True, True]

        async def taken_again_meanwhile(k, v, **kw):
            if k == key and armed[0]:
                armed[0] = False
                await a.release(1, "run-a")
                assert await a.claim(1, "run-a")
            return await real_set(k, v, **kw)

        async def let_go_while_read(k):
            if k == key and not armed[0] and armed[1]:
                armed[1] = False
                await a.release(1, "run-a")
                assert await b.claim(1, "run-b")
            return await real_get(k)

        monkeypatch.setattr(a.r, "set", taken_again_meanwhile)
        monkeypatch.setattr(a.r, "get", let_go_while_read)
        await asyncio.sleep(1.0)
        assert armed == [False, False] and not lost
        assert await b.owner(1) == "run-b"


async def test_the_heartbeat_outlives_a_redis_error(redis_url, monkeypatch):
    async with two_buses(redis_url, ttl=0.6) as (a, b):
        assert await a.claim(6, "run-a")
        await a.r.delete(a.k("lease", 6))  # expired while cut off: the next beat takes it back
        real_set, failures = a.r.set, [redis.ConnectionError("Redis went away")]

        async def flaky(key, value, **kw):
            if failures:
                raise failures.pop()
            return await real_set(key, value, **kw)

        monkeypatch.setattr(a.r, "set", flaky)
        await asyncio.sleep(1.0)  # five beats: the first fails
        assert not failures
        assert await b.owner(6) == "run-a"
        await asyncio.sleep(1.0)  # still refreshed, past its TTL
        assert await b.owner(6) == "run-a"


async def test_a_sighting_that_expires_as_it_is_recorded_still_answers(redis_url):
    """The sighting's key can expire between recording it and reading it back. Short sightings, many
    times over, make that moment likely."""
    async with two_buses(redis_url) as (a, _):
        for i in range(3000):
            assert 0 <= await a.seen_for(f"brief:{i % 3}", ttl=0.001) <= 0.001


async def test_sandbox_use_is_shared(redis_url):
    async with two_buses(redis_url) as (a, b):
        assert await b.last_used([1, 2]) == {}
        await a.touch(1)
        first = (await b.last_used([1, 2]))[1]
        await asyncio.sleep(0.01)
        await b.touch(1)
        assert set(await a.last_used([1, 2])) == {1} and (await a.last_used([1]))[1] > first


@pytest.mark.parametrize("kind", ["local", "redis"])
async def test_a_lock_has_one_holder_within_a_process_too(kind, request):
    """A second lock() in the same process fails: else one unlock would free the lock for both holders."""
    async with contextlib.AsyncExitStack() as stack:
        if kind == "local":
            b = bus.LocalBus()
        else:
            b, _ = await stack.enter_async_context(two_buses(request.getfixturevalue("redis_url")))
        assert await b.lock("task:1") and await b.locked(["task:1", "task:2"]) == {"task:1"}
        assert not await b.lock("task:1")
        await b.unlock("task:1")
        assert await b.locked(["task:1"]) == set()
        assert await b.lock("task:1")


async def test_inbox_is_shared_and_read_once(redis_url):
    async with two_buses(redis_url) as (a, b):
        await a.push(4, {"kind": "text", "text": "one"})
        await b.push(4, {"kind": "text", "text": "two"})
        assert await a.pending(4)
        assert [i["text"] for i in await b.take(4)] == ["one", "two"]
        assert await a.take(4) == [] and not await a.pending(4)


async def test_feed_replays_then_streams_to_another_process(redis_url):
    async with two_buses(redis_url) as (a, b):
        assert await a.claim(5, "r5")
        local = a.feed(5, "r5", local=True)
        a.publish(local, {"type": "delta", "text": "hel"})
        await asyncio.sleep(0.2)
        remote = b.feed(5, "r5")  # joins late: gets the replay, then live events
        q = remote.listen()
        a.publish(local, {"type": "delta", "text": "lo"})
        await a.release(5, "r5")
        a.publish(local, {"type": "done", "stop_reason": "end_turn", "error": None, "ok": True})
        got = [await asyncio.wait_for(q.get(), 5) for _ in range(3)]
        assert [e.get("text") for e in got[:2]] == ["hel", "lo"]
        assert got[2]["type"] == "done" and got[2]["ok"]
        assert b.feed(5, "r5") is remote  # one tail per run per process


async def test_feed_of_a_run_whose_process_died_ends_with_an_error(redis_url):
    async with two_buses(redis_url, ttl=0.6) as (a, b):
        assert await a.claim(6, "r6")
        a.publish(a.feed(6, "r6", local=True), {"type": "delta", "text": "partial"})
        await asyncio.sleep(0.2)
        crash(a)
        done = await asyncio.wait_for(b.feed(6, "r6").wait(), 15)
        assert done["error"] == bus.LOST and not done["ok"]


async def test_signals_reach_every_process(redis_url):
    seen: list[str] = []
    bus.handle("test-ping", lambda m: seen.append(m["from"]))
    async with two_buses(redis_url) as (a, b):
        await a.signal({"op": "test-ping", "from": "a"})
        for _ in range(50):
            if len(seen) == 2:
                break
            await asyncio.sleep(0.05)
        assert seen == ["a", "a"]  # both processes (a included) heard it


async def test_hold_waits_for_another_process(redis_url):
    async with two_buses(redis_url) as (a, b):
        order: list[str] = []

        async def first():
            async with a.hold("sandbox:1"):
                order.append("a in")
                await asyncio.sleep(0.4)
                order.append("a out")

        async def second():
            await asyncio.sleep(0.1)
            async with b.hold("sandbox:1"):
                order.append("b in")

        await asyncio.gather(first(), second())
        assert order == ["a in", "a out", "b in"]
        with pytest.raises(TimeoutError):
            async with a.hold("sandbox:2"):
                async with b.hold("sandbox:2", timeout=0.3):
                    pass


async def test_a_slow_redis_holds_up_the_caller_not_the_event_loop(redis_url):
    async with two_buses(redis_url) as (a, _):
        ticks = 0

        async def tick():
            nonlocal ticks
            while True:
                await asyncio.sleep(0.01)
                ticks += 1

        ticker = asyncio.create_task(tick())
        try:
            with redis.Redis.from_url(redis_url) as admin:
                admin.client_pause(400, all=False)  # writes wait 0.4 s; reads and this client go on
            started = asyncio.get_running_loop().time()
            await a.push(7, {"kind": "text", "text": "hi"})
            waited = asyncio.get_running_loop().time() - started
        finally:
            ticker.cancel()
        assert waited > 0.3  # the push did wait for Redis
        assert ticks > waited / 0.01 / 2  # and the loop ran other work all the while


async def test_calls_work_again_once_redis_drops_its_connections(redis_url):
    async with two_buses(redis_url) as (a, _):
        await a.push(8, {"kind": "text", "text": "before"})
        with redis.Redis.from_url(redis_url) as admin:  # what a Redis restart does to every pooled connection
            admin.client_kill_filter(_type="normal", skipme=True)
        await asyncio.sleep(0.2)
        await a.push(8, {"kind": "text", "text": "after"})
        assert [i["text"] for i in await a.take(8)] == ["before", "after"]


async def test_close_gives_up_on_a_redis_that_hangs(redis_url, monkeypatch):
    """A stopping app process closes the bus last, inside its pod's grace period: a Redis that doesn't answer
    must not hold it there. What it held expires with the TTL instead."""
    monkeypatch.setattr(bus, "BUS_CLOSE_TIMEOUT", 0.5)
    pause = 3.0
    async with two_buses(redis_url) as (a, _):
        assert await a.claim(9, "run-a")
        await a.push(9, {"kind": "text", "text": "unsent"})
        with redis.Redis.from_url(redis_url) as admin:
            admin.client_pause(int(pause * 1000), all=True)
        clock = asyncio.get_running_loop().time
        started = clock()
        await a.close()
        took = clock() - started
        await asyncio.sleep(pause - took + 0.2)  # Redis answers again: the later tests share it
    assert took < bus.BUS_CLOSE_TIMEOUT + 0.5, took


@pytest.mark.parametrize("kind", ["local", "redis"])
async def test_a_sighting_counts_from_the_first_until_forgotten(kind, request):
    async with contextlib.AsyncExitStack() as stack:
        if kind == "local":
            a = b = bus.LocalBus()
        else:
            a, b = await stack.enter_async_context(two_buses(request.getfixturevalue("redis_url")))
        assert await a.seen_for("free:task:1", ttl=60) < 0.1
        await asyncio.sleep(0.3)
        assert 0.25 <= await b.seen_for("free:task:1", ttl=60) < 1
        await b.forget(["free:task:1", "free:task:2"])
        assert await a.seen_for("free:task:1", ttl=60) < 0.1


@pytest.mark.parametrize("kind", ["local", "redis"])
async def test_hits_count_in_a_window_every_process_shares(kind, request):
    """Rate limits: what one process counts, the others see; the count starts again once its window is over."""
    async with contextlib.AsyncExitStack() as stack:
        if kind == "local":
            a = b = bus.LocalBus()
        else:
            a, b = await stack.enter_async_context(two_buses(request.getfixturevalue("redis_url")))
        assert await a.hits("tries:x", window=0.5) == 1
        assert await b.hits("tries:x", window=0.5) == 2
        assert await b.hits("tries:x", window=0.5, add=0) == 2  # reading doesn't count
        assert await a.hits("tries:y", window=0.5, add=0) == 0
        await asyncio.sleep(0.7)
        assert await b.hits("tries:x", window=0.5, add=0) == 0
        assert await a.hits("tries:x", window=0.5) == 1


async def test_hits_stay_fast_with_many_keys():
    """Every client address that tries counts under its own name. A process that has seen many of them answers each
    hit at once (the event loop doesn't stall), and keeps a bounded number of them."""
    import time

    b = bus.LocalBus()
    n, start = 0, time.perf_counter()
    while n < 3 * bus.HITS_MAX and time.perf_counter() - start < 3:
        await b.hits(f"invite-failures:10.0.{n}", window=600)
        n += 1
    assert n == 3 * bus.HITS_MAX, f"{n} hits in 3 s: each hit costs more as names pile up"
    assert len(b._hits) <= bus.HITS_MAX
    # The oldest names make room; the newest still count.
    assert await b.hits(f"invite-failures:10.0.{n - 1}", window=600, add=0) == 1
    assert await b.hits("invite-failures:10.0.0", window=600, add=0) == 0


async def test_reading_hits_keeps_nothing():
    b = bus.LocalBus()
    for i in range(100):
        assert await b.hits(f"never-hit:{i}", window=600, add=0) == 0
    assert b._hits == {}


@pytest.mark.parametrize("kind", ["local", "redis"])
async def test_home_refresh_lock_holds_across_processes(kind, request):
    """Home refresh lock (`home:<user>`) prevents two processes from running refreshes at the same time."""
    async with contextlib.AsyncExitStack() as stack:
        if kind == "local":
            a = b = bus.LocalBus()
        else:
            a, b = await stack.enter_async_context(two_buses(request.getfixturevalue("redis_url")))
        assert await a.lock("home:42")
        assert not await b.lock("home:42")
        await a.unlock("home:42")
        assert await b.lock("home:42")
        await b.unlock("home:42")
