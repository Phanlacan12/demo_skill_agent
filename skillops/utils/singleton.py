"""Metaclass Singleton dùng chung, an toàn khi nhiều thread cùng khởi tạo."""

import threading


class Singleton(type):
    """Lớp dùng `metaclass=Singleton` chỉ có một instance trong mỗi tiến trình.

    Lần gọi đầu tiên tạo instance (dùng tham số của lần đó); các lần sau trả về đúng
    instance đó và bỏ qua tham số. `Cls.reset()` xóa instance (khi test hoặc khi cần
    nạp lại cấu hình); `Singleton.reset_all()` xóa mọi instance.
    """

    _instances: dict[type, object] = {}
    # RLock: singleton này được phép khởi tạo singleton khác trong __init__
    _lock = threading.RLock()

    def __call__(cls, *args, **kwargs):
        """Trả về instance duy nhất của lớp, tạo ở lần gọi đầu tiên."""
        if cls not in cls._instances:
            with cls._lock:
                if cls not in cls._instances:
                    cls._instances[cls] = super().__call__(*args, **kwargs)
        return cls._instances[cls]

    def reset(cls) -> None:
        """Xóa instance của lớp này; lần gọi sau tạo instance mới."""
        with cls._lock:
            cls._instances.pop(cls, None)

    @classmethod
    def reset_all(mcs) -> None:
        """Xóa instance của mọi lớp dùng metaclass này.

        Gọi trên ConfigSingleton thì chỉ xóa các lớp ConfigSingleton.
        """
        with mcs._lock:
            for cls in [c for c in mcs._instances if isinstance(c, mcs)]:
                mcs._instances.pop(cls, None)


class ConfigSingleton(Singleton):
    """Singleton giữ một SkillOpsConfig ở thuộc tính `cfg`.

    `cfg` là tham số đầu tiên của __init__.
    - Lần đầu: `SkillService(cfg)` tạo instance với config đó.
    - Lần sau: `SkillService()` trả về đúng instance cũ.
    - Gọi lại với một config KHÁC -> RuntimeError, để không âm thầm chạy theo config
      cũ. Muốn đổi config: `SkillService.reset()` (hoặc `reset_all()`) rồi tạo lại.
    """

    def __call__(cls, *args, **kwargs):
        """Như Singleton, nhưng từ chối config khác với config của instance đang có."""
        instance = cls._instances.get(cls)
        if instance is None:
            return super().__call__(*args, **kwargs)
        cfg = kwargs.get("cfg", args[0] if args else None)
        if cfg is not None and cfg != getattr(instance, "cfg", None):
            raise RuntimeError(
                f"{cls.__name__} đã được khởi tạo với config khác; "
                f"gọi {cls.__name__}.reset() trước khi đổi config"
            )
        return instance
