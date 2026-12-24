"""Tính lại TPS, storage, CPU, RAM, headroom bằng code (công thức ghi trong
knowledge_base/checklists/sizing.yaml).

Nguyên tắc: con số do code tính; LLM chỉ diễn giải kết quả, không tự làm phép tính.
Module này chỉ tính và so sánh; việc quy ra PASS/FAIL theo tiêu chí SIZ-* nằm ở
src/checklist/deterministic.py.
"""

from src.config import SizingThresholds
from src.parsers.sizing_parser import SizingInput
from src.schemas.audit import SizingCheck, SizingResult

REQUIRED_INPUTS = ("dau", "req_per_user_per_day")  # thiếu thì không tính được gì
OPTIONAL_INPUTS = (
    "peak_factor",
    "record_size_kb",
    "retention_days",
    "replication_factor",
    "growth_rate_yearly",
    "tps_per_core",
)


def recalc_sizing(inp: SizingInput, th: SizingThresholds) -> SizingResult:
    v = inp.values()
    res = SizingResult(
        inputs=v,
        missing_inputs=[k for k in (*REQUIRED_INPUTS, *OPTIONAL_INPUTS) if k not in v],
    )
    if any(k not in v for k in REQUIRED_INPUTS):
        return res

    peak_factor = v.get("peak_factor", th.default_peak_factor)
    growth = (1 + v.get("growth_rate_yearly", 0.0)) ** th.planning_years
    headroom = th.headroom_min

    # --- TPS ---
    avg_tps = v["dau"] * v["req_per_user_per_day"] / 86_400
    peak_tps = avg_tps * peak_factor * growth
    res.computed.update(avg_tps=round(avg_tps, 2), peak_tps=round(peak_tps, 2))
    res.checks.append(
        _compare(
            "peak_tps",
            "TPS",
            v.get("declared_peak_tps"),
            peak_tps,
            th,
            f"DAU × req/user/day / 86400 × peak_factor({peak_factor:g}) × "
            f"(1 + growth)^{th.planning_years}",
        )
    )

    # --- CPU ---
    if "tps_per_core" in v:
        cores = peak_tps / v["tps_per_core"] / (1 - headroom)
        res.computed["cpu_cores"] = round(cores, 1)
        res.checks.append(
            _compare(
                "cpu_cores",
                "core",
                v.get("declared_cpu_cores"),
                cores,
                th,
                f"peak_tps / tps_per_core / (1 - {headroom:g})",
            )
        )
        if v.get("declared_cpu_cores"):
            res.computed["cpu_util_at_peak"] = round(
                (peak_tps / v["tps_per_core"]) / v["declared_cpu_cores"], 3
            )
    else:
        res.checks.append(
            SizingCheck(
                metric="cpu_cores",
                unit="core",
                declared=v.get("declared_cpu_cores"),
                status="skipped",
                note="Thiếu tps_per_core",
            )
        )

    # --- Storage ---
    if {"record_size_kb", "retention_days"} <= v.keys():
        write_ratio = v.get("write_ratio", th.default_write_ratio)
        storage_gb = (
            avg_tps
            * 86_400
            * write_ratio
            * v["record_size_kb"]
            * v["retention_days"]
            * v.get("replication_factor", 1)
            / 1024**2
            * growth
        )
        res.computed["storage_gb"] = round(storage_gb, 1)
        res.checks.append(
            _compare(
                "storage_gb",
                "GB",
                v.get("declared_storage_gb"),
                storage_gb,
                th,
                "avg_tps × 86400 × write_ratio × record_kb × retention × "
                "replication / 1024² "
                f"× (1 + growth)^{th.planning_years}",
            )
        )
    else:
        res.checks.append(
            SizingCheck(
                metric="storage_gb",
                unit="GB",
                declared=v.get("declared_storage_gb"),
                status="skipped",
                note="Thiếu record_size_kb hoặc retention_days",
            )
        )

    # --- RAM: kiểm tra nhất quán tổng RAM khai báo với số node × RAM/node ---
    # (chưa có mô hình RAM theo tải; bổ sung khi có tham số memory/request hoặc working
    # set)
    if {"instances", "ram_per_instance_gb"} <= v.keys():
        ram = v["instances"] * v["ram_per_instance_gb"]
        res.computed["ram_gb"] = round(ram, 1)
        res.checks.append(
            _compare(
                "ram_gb",
                "GB",
                v.get("declared_ram_gb"),
                ram,
                th,
                "instances × ram_per_instance",
            )
        )
    else:
        res.checks.append(
            SizingCheck(
                metric="ram_gb",
                unit="GB",
                declared=v.get("declared_ram_gb"),
                status="skipped",
                note="Thiếu instances hoặc ram_per_instance_gb",
            )
        )
    return res


def _compare(
    metric, unit, declared, computed, th: SizingThresholds, formula
) -> SizingCheck:
    c = SizingCheck(
        metric=metric,
        unit=unit,
        declared=declared,
        computed=round(computed, 2),
        formula=formula,
    )
    if declared is None or computed == 0:
        c.status, c.note = "skipped", "Không có giá trị khai báo để so sánh"
        return c
    c.deviation = round((declared - computed) / computed, 4)
    if c.deviation < -th.deviation_tolerance:
        c.status = "fail"
    elif c.deviation > th.overprovision_tolerance:
        c.status = "warn"
    return c
