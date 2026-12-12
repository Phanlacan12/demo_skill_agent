# make venv | make style | make test   (cần uv: https://docs.astral.sh/uv/)
PY_VERSION     := 3.11
VENV           := .venv
PYTHON         := $(VENV)/bin/python
STAMP          := $(VENV)/.installed

MAIN_FOLDER    := .
TEST_FOLDER    := tests
# skills/ là nội dung đăng ký lên MLflow (có digest): không format, không lint
# build/: agent/build do `pipeline.py package` sinh (chứa bản sao skill)
# agent_template/: tài liệu tham khảo hợp đồng Agent Review (chỉ đọc) — không format, không lint, không test
IGNORE_FOLDERS := .venv skills mlruns data __pycache__ build agent_template
comma          := ,
empty          :=
space          := $(empty) $(empty)
IGNORE_BLACK   := /($(subst $(space),|,$(IGNORE_FOLDERS)))/
IGNORE_FLAKE8  := $(subst $(space),$(comma),$(IGNORE_FOLDERS))
IGNORE_ISORT   := $(foreach d,$(IGNORE_FOLDERS),--skip $(d))
IGNORE_PYTEST  := $(foreach d,$(IGNORE_FOLDERS),--ignore=$(d))
IGNORE_PYLINT  := skillops api.py pipeline.py agent/app.py $(TEST_FOLDER) --ignore=$(subst $(space),$(comma),$(IGNORE_FOLDERS))

.DEFAULT_GOAL := help
.PHONY: help venv check-python style test clean package agent-image agent-test

help:  ## Liệt kê các lệnh
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  make %-12s %s\n", $$1, $$2}'

venv: check-python $(STAMP)  ## Tạo .venv bằng uv (Python 3.11) và cài requirements-dev.txt

# .venv đang dùng Python khác 3.11 thì tạo lại
check-python:
	@command -v uv >/dev/null || { echo "Chưa có uv: curl -LsSf https://astral.sh/uv/install.sh | sh"; exit 1; }
	@if [ -x $(PYTHON) ] && [ "$$($(PYTHON) -c 'import sys; print("%d.%d" % sys.version_info[:2])')" != "$(PY_VERSION)" ]; then \
		echo "--- .venv đang dùng $$($(PYTHON) -V), tạo lại bằng Python $(PY_VERSION) ---"; \
		uv venv --clear --python $(PY_VERSION) $(VENV); rm -f $(STAMP); fi

# chỉ cài lại khi file requirements thay đổi
$(STAMP): requirements.txt requirements-dev.txt
	@test -x $(PYTHON) || uv venv --python $(PY_VERSION) $(VENV)
	uv pip install --python $(PYTHON) -r requirements-dev.txt
	@touch $@

style: venv  ## Format code: black + flake8 + isort
	@echo "--- Ignoring: $(IGNORE_FOLDERS) ---"
	$(PYTHON) -m black $(MAIN_FOLDER) --extend-exclude '$(IGNORE_BLACK)'
	$(PYTHON) -m flake8 $(MAIN_FOLDER) --exclude=$(IGNORE_FLAKE8)
	$(PYTHON) -m isort $(MAIN_FOLDER) $(IGNORE_ISORT)

test: venv  ## flake8 + mypy + pytest + pylint (không cần MLflow server hay API key)
	$(PYTHON) -m flake8 $(MAIN_FOLDER) --exclude=$(IGNORE_FLAKE8)
	$(PYTHON) -m mypy $(foreach d,$(IGNORE_FOLDERS),--exclude '(^|/)$(d)/') $(MAIN_FOLDER)
	$(PYTHON) -m pytest -s --durations=0 --disable-warnings $(TEST_FOLDER)/ $(IGNORE_PYTEST)
	$(PYTHON) -m pylint $(IGNORE_PYLINT)

# ===== Agent A2A trên nền tảng Agent Review (hợp đồng agent-a2a/v1, gọi LLM cách direct) =====
AGENT_IMAGE := agent-phan-loai-van-ban

package: venv  ## Đóng gói bản skill đã promote thành agent/build/: make package V=<version>
	@test -n "$(V)" || { echo "Thiếu V: make package V=<version skill trong MLflow>"; exit 1; }
	$(PYTHON) pipeline.py package --version $(V)

agent-image: venv  ## package + docker build image agent A2A <AGENT_IMAGE>:1.<V>.0
	@test -n "$(V)" || { echo "Thiếu V: make agent-image V=<version skill trong MLflow>"; exit 1; }
	AV=$$($(PYTHON) pipeline.py package --version $(V)) && \
	docker build -f agent/Dockerfile --build-arg VERSION=$$AV --build-arg SKILL_VERSION=$(V) -t $(AGENT_IMAGE):$$AV .

agent-test: venv  ## Chỉ chạy test agent A2A theo hợp đồng (card, A0–A4, P3, E1, E2, B5)
	$(PYTHON) -m pytest -s --disable-warnings $(TEST_FOLDER)/test_a2a_contract.py $(TEST_FOLDER)/test_a2a_units.py

clean:  ## Xóa cache (giữ .venv)
	find . -path ./$(VENV) -prune -o -type d \( -name __pycache__ -o -name .pytest_cache -o -name .mypy_cache \) -print | xargs rm -rf
