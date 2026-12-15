"""Gate: ngưỡng metric để một version được promote."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Bound:
    """Khoảng cho phép của một metric; min / max bỏ trống là không giới hạn."""

    min: float | None = None
    max: float | None = None

    def ok(self, value: float) -> bool:
        """value nằm trong khoảng cho phép."""
        too_low = self.min is not None and value < self.min
        too_high = self.max is not None and value > self.max
        return not (too_low or too_high)

    @classmethod
    def from_spec(cls, name: str, spec: Any) -> "Bound":
        """spec: số (tối thiểu) hoặc {min: .., max: ..}."""
        if not isinstance(spec, Mapping):
            return cls(min=float(spec))
        if unknown := set(spec) - {"min", "max"}:
            raise ValueError(
                f"eval.gate.{name}: chỉ nhận min/max, không nhận {sorted(unknown)}"
            )
        low, high = spec.get("min"), spec.get("max")
        return cls(
            None if low is None else float(low), None if high is None else float(high)
        )


@dataclass(frozen=True)
class Gate:
    """Ngưỡng để promote.

    thresholds: {metric: Bound}.
    compare_metric: càng cao càng tốt, dùng để so với bản đang mang alias.
    """

    thresholds: Mapping[str, Bound] = field(default_factory=dict)
    compare_metric: str | None = None

    @classmethod
    def from_config(
        cls, spec: Mapping[str, Any], compare_metric: str | None = None
    ) -> "Gate":
        """Dựng từ spec: {accuracy: 0.85}, {latency_p50_ms: {max: 2000}}, ...

        Mỗi metric là một số (tối thiểu) hoặc {min: .., max: ..}.
        """
        thresholds = {
            str(k): Bound.from_spec(str(k), v) for k, v in (spec or {}).items()
        }
        return cls(thresholds, compare_metric or None)

    @property
    def metrics(self) -> list[str]:
        """Tên các metric có ngưỡng."""
        return list(self.thresholds)

    def failures(self, metrics: Mapping[str, Any]) -> list[str]:
        """Metric không đạt ngưỡng (thiếu metric cũng tính là không đạt)."""
        return [
            k
            for k, bound in self.thresholds.items()
            if metrics.get(k) is None or not bound.ok(float(metrics[k]))
        ]

    def as_dict(self) -> dict[str, dict[str, float]]:
        """Ngưỡng dạng dict để ghi vào params của run."""
        return {
            k: {n: v for n, v in (("min", b.min), ("max", b.max)) if v is not None}
            for k, b in self.thresholds.items()
        }
