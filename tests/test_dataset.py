"""GoldsetLoader: đọc goldset nhiều định dạng, kiểm cột, digest."""

import json

import pytest

from skillops.evaluation import GoldsetLoader

ROWS = [{"q": "câu 1", "a": "đáp 1"}, {"q": "câu 2", "a": "đáp 2"}]


class GoldsetWriter:
    """Ghi goldset thử theo đuôi file."""

    @staticmethod
    def write(path, rows):
        """jsonl (kèm dòng trống cuối), json (mảng) hoặc csv."""
        if path.suffix == ".jsonl":
            lines = [json.dumps(r, ensure_ascii=False) for r in rows]
            path.write_text("\n".join(lines) + "\n\n", encoding="utf-8")
        elif path.suffix == ".json":
            path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
        else:
            body = "".join(f"{r['q']},{r['a']}\n" for r in rows)
            path.write_text("q,a\n" + body, encoding="utf-8")
        return path


def test_example_goldset(cfg):
    """Goldset của ví dụ: 17 mẫu, expected lấy từ cột label."""
    ev = cfg.eval
    cases = GoldsetLoader().load(cfg.dataset_path, ev.input_field, ev.expected_field)
    assert len(cases) == 17
    assert cases[0].inputs and cases[0].expected == cases[0].row["label"]


@pytest.mark.parametrize("suffix", [".jsonl", ".json", ".csv"])
def test_formats(tmp_path, suffix):
    """jsonl, json, csv cho cùng kết quả."""
    path = GoldsetWriter.write(tmp_path / f"gold{suffix}", ROWS)
    cases = GoldsetLoader().load(path, "q", "a")
    assert [(c.inputs, c.expected) for c in cases] == [
        ("câu 1", "đáp 1"),
        ("câu 2", "đáp 2"),
    ]


def test_without_expected(tmp_path):
    """expected_field=None: mẫu không có đáp án."""
    path = tmp_path / "g.jsonl"
    path.write_text('{"text": "a"}\n', encoding="utf-8")
    assert GoldsetLoader().load(path, expected_field=None)[0].expected is None


@pytest.mark.parametrize(
    "content, name, match",
    [
        ('{"khac": "a"}\n', "g.jsonl", "thiếu cột input"),
        ('{"text": "a"}\n', "g.jsonl", "thiếu cột expected"),
        ("", "g.jsonl", "rỗng"),
        ('{"text": "a"}', "g.json", "mảng"),
        ("x", "g.txt", "không hỗ trợ"),
    ],
)
def test_invalid(tmp_path, content, name, match):
    """Goldset sai -> ValueError có thông báo rõ."""
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match=match):
        GoldsetLoader().load(path)


def test_missing_file(tmp_path):
    """Không có file -> FileNotFoundError."""
    with pytest.raises(FileNotFoundError):
        GoldsetLoader().load(tmp_path / "khong-co.jsonl")


def test_digest(tmp_path):
    """sha256 khác nhau cho nội dung khác nhau."""
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_text("x", encoding="utf-8")
    b.write_text("y", encoding="utf-8")
    digest = GoldsetLoader.digest
    assert digest(a) != digest(b) and len(digest(a)) == 64


# ---------- nhiều cột ----------
MULTI = [
    {
        "tieu_de": "Sự cố mạng",
        "noi_dung": "Mất kết nối tòa B",
        "don_vi": "CNTT",
        "do_khan": "khẩn",
        "nhom": "x",
    },
    {
        "tieu_de": "Nghỉ phép",
        "noi_dung": "Xin nghỉ 2 ngày",
        "don_vi": "Nhân sự",
        "do_khan": None,
    },
]


def test_multi_input_columns_become_json_object(tmp_path):
    """input_field nhiều cột: agent nhận JSON object đúng thứ tự cột khai báo."""
    path = GoldsetWriter.write(tmp_path / "g.jsonl", MULTI)
    cases = GoldsetLoader().load(path, ["tieu_de", "noi_dung"], "don_vi")
    assert json.loads(cases[0].inputs) == {
        "tieu_de": "Sự cố mạng",
        "noi_dung": "Mất kết nối tòa B",
    }
    assert list(json.loads(cases[0].inputs)) == ["tieu_de", "noi_dung"]
    assert cases[0].expected == "CNTT" and not cases[0].multi_expected


def test_multi_expected_list_and_mapping(tmp_path):
    """expected_field danh sách -> dict theo tên cột; mapping -> theo khóa đầu ra."""
    path = GoldsetWriter.write(tmp_path / "g.jsonl", MULTI)
    cases = GoldsetLoader().load(path, "tieu_de", ["don_vi", "do_khan"])
    assert cases[0].multi_expected
    assert cases[0].expected == {"don_vi": "CNTT", "do_khan": "khẩn"}
    assert cases[1].expected == {"don_vi": "Nhân sự", "do_khan": None}
    mapped = GoldsetLoader().load(path, "tieu_de", {"unit": "don_vi"})
    assert mapped[0].expected == {"unit": "CNTT"}


def test_multi_columns_missing(tmp_path):
    """Thiếu một trong các cột input / expected -> lỗi nêu đúng tên cột."""
    path = GoldsetWriter.write(tmp_path / "g.jsonl", MULTI)
    with pytest.raises(ValueError, match="thiếu cột input 'khong_co'"):
        GoldsetLoader().load(path, ["tieu_de", "khong_co"], None)
    with pytest.raises(ValueError, match="thiếu cột expected 'khong_co'"):
        GoldsetLoader().load(path, "tieu_de", ["don_vi", "khong_co"])
    with pytest.raises(ValueError, match="input_field"):
        GoldsetLoader().load(path, [], None)


def test_field_param_roundtrip():
    """Param MLflow: một cột giữ nguyên tên (như trước), nhiều cột ghi JSON."""
    gl = GoldsetLoader
    assert gl.field_param("text") == "text" and gl.parse_field_param("text") == "text"
    assert gl.field_param(None) == "None" and gl.parse_field_param("None") is None
    for spec in (["a", "b"], {"k": "cot"}):
        assert gl.parse_field_param(gl.field_param(spec)) == spec
