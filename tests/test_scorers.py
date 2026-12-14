"""Score, các scorer built-in / custom / callable / mlflow và ScorerFactory."""

import json

import pytest
from conftest import DEV

from skillops.agent import AgentResult
from skillops.evaluation import (
    CallableScorer,
    Contains,
    EvalCase,
    Evaluator,
    ExactMatch,
    JsonSchema,
    MlflowScorer,
    Score,
    Scorer,
    ScorerFactory,
    ValidJson,
)

UNIT = "Phòng Kỹ thuật - CNTT"
CASE = EvalCase("Báo cáo sự cố", UNIT, {"text": "Báo cáo sự cố", "label": UNIT})


def res(output=None, text=None):
    """AgentResult giả: output JSON, hoặc câu trả lời dạng chữ."""
    text = text if text is not None else json.dumps(output, ensure_ascii=False)
    return AgentResult(text, output, output is not None, 1.0, 3)


def value(raw):
    """Giá trị số của kết quả scorer sau khi chuẩn hóa."""
    return Score.of(raw).value


GOOD = res({"don_vi": UNIT, "ly_do": "sự cố"})


class AlwaysRight(Scorer):
    """Scorer tự viết luôn cho 1 điểm."""

    name = "luon_dung"

    def score(self, result, case):
        """Luôn đúng."""
        return 1


class FakeAgent:
    """Agent giả luôn trả GOOD."""

    skill_dir = "."

    def invoke(self, _text):
        """Bỏ qua văn bản, trả GOOD."""
        return GOOD


# ---------- Score.of ----------
@pytest.mark.parametrize(
    "raw, expected",
    [
        (True, 1.0),
        (False, 0.0),
        (0.5, 0.5),
        (1, 1.0),
        ("yes", 1.0),
        ("no", 0.0),
        ("0.25", 0.25),
        (None, None),
    ],
)
def test_score_of(raw, expected):
    """bool, số, "yes"/"no", chuỗi số, None."""
    assert value(raw) == expected


def test_score_of_feedback():
    """mlflow Feedback và list Feedback; chuỗi không rõ -> lỗi."""
    from mlflow.entities import Feedback

    feedback = Feedback(name="x", value="yes", rationale="vì đúng")
    assert Score.of(feedback) == Score(1.0, "vì đúng")
    assert value([Feedback(value=1.0), Feedback(value=0.0)]) == 0.5
    with pytest.raises(ValueError):
        Score.of("không rõ")


# ---------- built-in ----------
def test_exact_match():
    """So output[output_key] với đáp án; không có đáp án thì không chấm."""
    s = ExactMatch("don_vi")
    assert s.name == "accuracy"
    assert value(s.score(GOOD, CASE)) == 1.0
    assert value(s.score(res({"don_vi": "Khác"}), CASE)) == 0.0
    assert value(s.score(res(text="khong json"), CASE)) == 0.0
    assert s.score(GOOD, EvalCase("x")) is None


def test_exact_match_whole_text_and_normalize():
    """Không có output_key: so cả câu trả lời; normalize bỏ hoa thường."""
    case = EvalCase("q", "Phòng  Kỹ thuật - CNTT")
    assert value(ExactMatch().score(res(text=" Phòng  Kỹ thuật - CNTT\n"), case)) == 1
    lower = res(text="phòng kỹ thuật - cntt")
    assert value(ExactMatch(normalize=True).score(lower, case)) == 1.0


def test_valid_json_and_contains():
    """ValidJson theo valid_json; Contains tìm đáp án trong câu trả lời."""
    assert value(ValidJson().score(GOOD, CASE)) == 1.0
    assert value(ValidJson().score(res(text="x"), CASE)) == 0.0
    assert value(Contains("don_vi").score(GOOD, EvalCase("q", "kỹ thuật"))) == 1.0
    assert value(Contains().score(res(text="abc"), EvalCase("q", "zz"))) == 0.0


def test_json_schema_from_skill_dir(skill_dir):
    """Schema đọc từ thư mục skill: thiếu trường, sai kiểu, trường thừa."""
    s = JsonSchema("assets/output-schema.json")
    s.setup(skill_dir)
    assert s.score(GOOD, CASE) == Score(1.0)
    assert s.score(res({"don_vi": "x"}), CASE).value == 0.0
    assert s.score(res({"don_vi": 1, "ly_do": "x"}), CASE).value == 0.0
    extra = res({"don_vi": "x", "ly_do": "y", "them": 1})
    assert s.score(extra, CASE).value == 0.0
    assert s.score(res(text="x"), CASE).value == 0.0
    with pytest.raises(FileNotFoundError):
        JsonSchema("khong-co.json").setup(skill_dir)


def test_json_schema_inline():
    """Schema inline: enum, integer (bool không phải integer)."""
    s = JsonSchema({"properties": {"n": {"type": "integer", "enum": [1, 2]}}})
    assert s.score(res({"n": 1}), CASE).value == 1.0
    assert s.score(res({"n": 3}), CASE).value == 0.0
    assert s.score(res({"n": True}), CASE).value == 0.0


# ---------- custom / callable / mlflow ----------
def test_factory_is_singleton():
    """ScorerFactory dùng chung một instance."""
    assert ScorerFactory() is ScorerFactory()


def test_custom_scorer_instance_and_class():
    """Instance Scorer giữ nguyên; lớp nạp qua `custom` được khởi tạo."""
    factory = ScorerFactory()
    assert factory.build(AlwaysRight()).name == "luon_dung"
    spec = {"type": "custom", "target": "test_scorers:AlwaysRight", "name": "khac"}
    scorer = factory.build(spec)
    assert isinstance(scorer, AlwaysRight) and scorer.name == "khac"


def test_custom_from_example():
    """Scorer CoLyDo của ví dụ, nạp như trong skillops.yaml."""
    spec = {"type": "custom", "target": "phan_loai_scorers:CoLyDo"}
    s = ScorerFactory().build(spec, DEV)
    assert s.name == "co_ly_do"
    assert value(s.score(GOOD, CASE)) == 1.0
    fallback = res({"don_vi": "x", "ly_do": "không khớp, dùng mặc định"})
    assert value(s.score(fallback, CASE)) == 0.0
    assert value(s.score(res(text="x"), CASE)) == 0.0


def test_custom_must_subclass_scorer():
    """target không phải Scorer -> TypeError."""
    with pytest.raises(TypeError, match="kế thừa Scorer"):
        ScorerFactory().build({"type": "custom", "target": "json:dumps"})


def test_callable_scorer():
    """Hàm Python thành CallableScorer, tên lấy theo tên hàm."""

    def dung(output, expected, _case):
        """Đúng đơn vị."""
        return output["don_vi"] == expected

    s = ScorerFactory().build(dung)
    assert isinstance(s, CallableScorer) and s.name == "dung"
    assert value(s.score(GOOD, CASE)) == 1.0


def test_register_new_type():
    """register thêm type dùng được trong spec; tên dành riêng / lớp lạ -> lỗi."""
    factory = ScorerFactory()
    factory.register("luon_dung", AlwaysRight)
    assert isinstance(factory.build("luon_dung"), AlwaysRight)
    with pytest.raises(ValueError, match="dành riêng"):
        factory.register("custom", AlwaysRight)
    with pytest.raises(TypeError, match="kế thừa Scorer"):
        factory.register("x", dict)


def test_mlflow_scorer_decorated_function():
    """Hàm gắn @scorer của MLflow được gọi với inputs / outputs / expectations."""
    from mlflow.genai.scorers import scorer

    seen = {}

    @scorer
    def dung_don_vi(inputs, outputs, expectations):
        """So outputs với expected_response."""
        seen.update(inputs=inputs, outputs=outputs, expectations=expectations)
        return outputs == expectations["expected_response"]

    s = ScorerFactory().build(dung_don_vi)
    assert isinstance(s, MlflowScorer) and s.name == "dung_don_vi"
    s.output_key = "don_vi"
    assert value(s.score(GOOD, CASE)) == 1.0
    assert seen["inputs"] == {"request": "Báo cáo sự cố"}
    assert seen["expectations"] == {"expected_response": UNIT}


def test_mlflow_builtin_by_name():
    """Scorer built-in của MLflow theo tên; tên không có -> lỗi."""
    spec = {
        "type": "mlflow",
        "scorer": "RegexMatch",
        "args": {"pattern": "CNTT"},
        "output_key": "don_vi",
    }
    assert isinstance(ScorerFactory().build(spec), MlflowScorer)
    with pytest.raises(ValueError, match="không có scorer"):
        ScorerFactory().build({"type": "mlflow", "scorer": "KhongCo"})


# ---------- build_all ----------
@pytest.mark.parametrize(
    "specs, match",
    [
        (["valid_json", "valid_json"], "trùng"),
        ([{"type": "khong_co"}], "không hỗ trợ"),
        ([{"type": "exact_match", "sai_khoa": 1}], "khóa không hỗ trợ"),
        ([{"type": "callable", "target": "khong_dung_dang"}], "module:attr"),
        ([{"type": "callable"}], "target"),
    ],
)
def test_build_all_errors(specs, match):
    """Spec sai -> ValueError có thông báo rõ."""
    with pytest.raises(ValueError, match=match):
        ScorerFactory().build_all(specs)


def test_build_all_defaults():
    """Bỏ trống: valid_json + exact_match."""
    names = [s.name for s in ScorerFactory().build_all([])]
    assert names == ["valid_json_rate", "accuracy"]


# ---------- Evaluator với scorer lỗi ----------
def test_scorer_error_does_not_stop_eval(cfg):
    """Scorer lỗi ở một mẫu: mẫu đó không có điểm, các scorer khác vẫn chấm."""

    def hong(_output, _expected, _case):
        """Luôn lỗi."""
        raise RuntimeError("hỏng")

    ev = Evaluator(cfg, scorers=[ValidJson(), CallableScorer(hong)])
    rows, metrics = ev.score_cases(FakeAgent(), [CASE, CASE])
    assert metrics["valid_json_rate"] == 1.0 and "hong" not in metrics
    assert rows[0]["hong"] is None and "hỏng" in rows[0]["hong_rationale"]


# ---------- expected_field nhiều cột ----------
MULTI = EvalCase("x", {"don_vi": UNIT, "do_khan": "khẩn"}, {}, multi_expected=True)
PART = EvalCase("x", {"don_vi": UNIT, "do_khan": None}, {}, multi_expected=True)


def test_exact_match_multi_by_key():
    """output_key chọn luôn khóa đáp án; expected_key khi tên khác nhau."""
    out = res({"don_vi": UNIT, "khan": "khẩn"})
    assert value(ExactMatch("don_vi").score(out, MULTI)) == 1.0
    assert value(ExactMatch("khan", expected_key="do_khan").score(out, MULTI)) == 1.0
    assert ExactMatch("khan", expected_key="do_khan").score(out, PART) is None
    with pytest.raises(ValueError, match="expected_key"):
        ExactMatch("khan").score(out, MULTI)


def test_exact_match_multi_whole_record():
    """Không output_key / expected_key: mọi khóa có đáp án phải đúng."""
    s = ExactMatch(name="dung_ca_ban_ghi")
    assert (
        value(s.score(res({"don_vi": UNIT, "do_khan": "khẩn", "ly_do": "z"}), MULTI))
        == 1.0
    )
    bad = Score.of(s.score(res({"don_vi": UNIT, "do_khan": "thường"}), MULTI))
    assert bad.value == 0.0 and "do_khan" in bad.rationale
    assert value(s.score(res({"don_vi": UNIT}), PART)) == 1.0  # khóa None bỏ qua
    assert value(s.score(res(text="khong json"), MULTI)) == 0.0


def test_contains_multi():
    """contains: theo khóa, hoặc mọi giá trị đáp án nằm trong câu trả lời."""
    out = res({"don_vi": UNIT, "do_khan": "KHẨN"})
    assert value(Contains("don_vi").score(out, MULTI)) == 1.0
    assert value(Contains().score(out, MULTI)) == 1.0
    assert value(Contains().score(res({"don_vi": UNIT}), MULTI)) == 0.0


def test_factory_accepts_expected_key():
    """YAML: {type: exact_match, output_key, expected_key}."""
    s = ScorerFactory().build(
        {"type": "exact_match", "output_key": "khan", "expected_key": "do_khan"}
    )
    assert value(s.score(res({"khan": "khẩn"}), MULTI)) == 1.0
