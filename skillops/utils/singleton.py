"""Metaclass Singleton dùng chung, an toàn khi nhiều thread cùng khởi tạo."""

import threading


class Singleton(type):
    """Lớp dùng `metaclass=Singleton` chỉ có một instance trong mỗi tiến trình.

    Lần gọi đầu tiên tạo instance (tham số của lần này được dùng); các lần sau trả về đúng instance
    đó và bỏ qua tham số. `Cls.reset()` xóa instance, dùng khi test hoặc khi cần nạp lại cấu hình.
    """

    _instances: dict[type, object] = {}
    _lock = threading.RLock()  # RLock: singleton này được phép khởi tạo singleton khác trong __init__

    def __call__(cls, *args, **kwargs):
        if cls not in cls._instances:
            with cls._lock:
                if cls not in cls._instances:
                    cls._instances[cls] = super().__call__(*args, **kwargs)
        return cls._instances[cls]

    def reset(cls) -> None:
        with cls._lock:
            cls._instances.pop(cls, None)
