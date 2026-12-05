from types import SimpleNamespace
import threading

import pytest

from backend.services.shared.native_process_pool import NativeProcessPool


def factory():
    return SimpleNamespace(closed=False)


def close(value):
    value.closed = True


def alive(value):
    return not value.closed


def checkout(pool, *, key='scope', identity='launch', checkpoint='cursor'):
    return pool.lease(key, identity, checkpoint, factory, close=close, alive=alive)


def test_only_explicit_success_commit_retains_a_process():
    pool = NativeProcessPool()
    with checkout(pool) as lease:
        abandoned = lease.value
    assert abandoned.closed
    with checkout(pool) as lease:
        committed = lease.value
        lease.retain('new-cursor')
    with checkout(pool, checkpoint='new-cursor') as lease:
        assert lease.reused and lease.value is committed
        lease.retain('cursor-3')
    pool.close()
    assert committed.closed


@pytest.mark.parametrize('change', [{'identity': 'changed-proxy'}, {'checkpoint': 'another-worker-committed'}])
def test_launch_or_durable_checkpoint_change_invalidates_old_process(change):
    pool = NativeProcessPool()
    with checkout(pool) as lease:
        old = lease.value
        lease.retain('cursor')
    with checkout(pool, **change) as lease:
        assert not lease.reused and old.closed and lease.value is not old
        lease.retain('cursor')
    pool.close()


def test_failure_after_retain_does_not_keep_uncertain_process():
    pool = NativeProcessPool()
    with pytest.raises(ValueError):
        with checkout(pool) as lease:
            value = lease.value
            lease.retain('cursor')
            raise ValueError('failed before request finalized')
    assert value.closed and not pool._entries


def test_lru_capacity_bound_and_active_lease_is_never_evicted():
    pool = NativeProcessPool(capacity=1)
    with checkout(pool, key='active') as first:
        active = first.value
        with checkout(pool, key='temporary-over-capacity') as second:
            temporary = second.value
            second.retain('cursor')
            assert not active.closed
        assert temporary.closed and not active.closed and len(pool._entries) == 1
        first.retain('cursor')
    with checkout(pool, key='replacement') as third:
        assert active.closed
        third.retain('cursor')
    assert len(pool._entries) == 1
    pool.close()


def test_active_process_is_not_reaped_and_old_cancel_does_not_kill_next_lease():
    pool = NativeProcessPool(ttl=1)
    with checkout(pool) as first:
        first._entry.touched -= 10
        pool.reap()
        assert not first.value.closed
        first.retain('cursor')
    with checkout(pool) as second:
        first.cancel()
        assert second.value is first.value and not second.value.closed
        second.retain('cursor')
    pool.close()


def test_reentrant_same_scope_is_rejected_not_shared():
    pool = NativeProcessPool()
    with checkout(pool) as lease:
        with pytest.raises(RuntimeError, match='already active'):
            with checkout(pool):
                pytest.fail('same scope cannot execute two turns concurrently')
        lease.retain('cursor')
    pool.close()


def test_slow_cancellation_does_not_hold_pool_lock_for_other_scopes():
    pool = NativeProcessPool()
    closing, release = threading.Event(), threading.Event()

    def slow_close(value):
        closing.set()
        release.wait(3)
        close(value)

    with pool.lease('slow', 'launch', 'cursor', factory, close=slow_close, alive=alive) as lease:
        cancelled = threading.Thread(target=lease.cancel)
        cancelled.start()
        try:
            assert closing.wait(1)
            entered = threading.Event()
            def use_other_scope():
                with checkout(pool, key='other'):
                    entered.set()
            other = threading.Thread(target=use_other_scope)
            other.start()
            assert entered.wait(1), 'Another scope must not wait for process termination'
            other.join(1)
            lease.retain('cursor')  # A late success cannot resurrect cancelled PID.
        finally:
            release.set()
            cancelled.join(2)
    assert lease.value.closed and not pool._entries


def test_retirement_drains_active_scope_without_cancelling_or_affecting_other_scope():
    pool = NativeProcessPool()
    with checkout(pool, key='other') as other:
        other.retain('cursor')
    with checkout(pool, key='auth-changed') as current:
        pool.retire_matching(lambda key: key == 'auth-changed')
        assert not current.value.closed and not other.value.closed
        current.retain('cursor')
    assert current.value.closed and not other.value.closed
    with checkout(pool, key='auth-changed') as next_turn:
        assert not next_turn.reused and next_turn.value is not current.value
    with checkout(pool, key='other') as retained_other:
        assert retained_other.reused and retained_other.value is other.value
        retained_other.retain('cursor')
    pool.close()


def test_retirement_also_covers_a_process_still_being_created():
    pool = NativeProcessPool()
    starting, proceed = threading.Event(), threading.Event()
    results = []
    def slow_factory():
        starting.set()
        assert proceed.wait(2)
        return factory()
    def turn():
        with pool.lease('auth-changed', 'launch', 'cursor', slow_factory, close=close, alive=alive) as lease:
            results.append(lease.value)
            lease.retain('cursor')
    thread = threading.Thread(target=turn)
    thread.start()
    try:
        assert starting.wait(1)
        pool.retire_matching(lambda key: key == 'auth-changed')
    finally:
        proceed.set()
        thread.join(3)
    assert results and results[0].closed and not pool._entries and not pool._pending
