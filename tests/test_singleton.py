"""Singleton và ConfigSingleton."""

import threading

import pytest

from skillops.utils import ConfigSingleton, Singleton


class Counter:
    """Đếm số lần khởi tạo trong test thread-safe."""

    calls: list[int] = []


def test_same_instance_and_first_args_win():
    """Lần gọi sau trả về đúng instance đầu, bỏ qua tham số."""

    class A(metaclass=Singleton):
        """Singleton có một tham số."""

        def __init__(self, x=0):
            """Giữ x."""
            self.x = x

    a = A(1)
    assert A(2) is a
    assert a.x == 1


def test_reset_creates_new_instance():
    """reset() xóa instance."""

    class B(metaclass=Singleton):
        """Singleton rỗng."""

    b = B()
    B.reset()
    assert B() is not b


def test_each_class_has_its_own_instance():
    """Mỗi lớp một instance riêng."""

    class C(metaclass=Singleton):
        """Singleton rỗng."""

    class D(metaclass=Singleton):
        """Singleton rỗng."""

    assert C() is not D()


def test_thread_safe_single_init():
    """20 thread cùng khởi tạo: __init__ chỉ chạy một lần."""
    Counter.calls = []

    class E(metaclass=Singleton):
        """Singleton đếm số lần __init__."""

        def __init__(self):
            """Ghi một lần gọi."""
            Counter.calls.append(1)

    threads = [threading.Thread(target=E) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(Counter.calls) == 1


def test_singleton_may_create_another_singleton_in_init():
    """RLock: tạo singleton khác trong __init__ không bị deadlock."""

    class Inner(metaclass=Singleton):
        """Singleton bên trong."""

    class Outer(metaclass=Singleton):
        """Singleton tạo Inner trong __init__."""

        def __init__(self):
            """Tạo Inner."""
            self.inner = Inner()

    assert Outer().inner is Inner()


class Holder(metaclass=ConfigSingleton):
    """ConfigSingleton giữ cfg."""

    def __init__(self, cfg):
        """Giữ cfg."""
        self.cfg = cfg


def test_config_singleton_same_config_ok():
    """Gọi lại với cùng config (hoặc không truyền) trả về instance cũ."""
    h = Holder({"a": 1})
    assert Holder({"a": 1}) is h
    assert Holder() is h
    assert Holder(cfg={"a": 1}) is h


def test_config_singleton_rejects_other_config():
    """Config khác -> RuntimeError; reset() rồi tạo lại thì được."""
    Holder({"a": 1})
    with pytest.raises(RuntimeError, match="config khác"):
        Holder({"a": 2})
    Holder.reset()
    assert Holder({"a": 2}).cfg == {"a": 2}


def test_reset_all_only_touches_own_metaclass():
    """ConfigSingleton.reset_all() không xóa Singleton thường."""

    class Plain(metaclass=Singleton):
        """Singleton thường."""

    plain, held = Plain(), Holder({"a": 1})
    ConfigSingleton.reset_all()
    assert Plain() is plain
    assert Holder({"a": 1}) is not held
