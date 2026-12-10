import threading

from skillops.utils import Singleton


def test_same_instance_and_first_args_win():
    class A(metaclass=Singleton):
        def __init__(self, x=0):
            self.x = x

    a = A(1)
    assert A(2) is a
    assert a.x == 1


def test_reset_creates_new_instance():
    class B(metaclass=Singleton):
        pass

    b = B()
    B.reset()
    assert B() is not b


def test_each_class_has_its_own_instance():
    class C(metaclass=Singleton):
        pass

    class D(metaclass=Singleton):
        pass

    assert C() is not D()


def test_thread_safe_single_init():
    calls = []

    class E(metaclass=Singleton):
        def __init__(self):
            calls.append(1)

    threads = [threading.Thread(target=E) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(calls) == 1


def test_singleton_may_create_another_singleton_in_init():
    class Inner(metaclass=Singleton):
        pass

    class Outer(metaclass=Singleton):
        def __init__(self):
            self.inner = Inner()  # RLock: không bị deadlock

    assert Outer().inner is Inner()
