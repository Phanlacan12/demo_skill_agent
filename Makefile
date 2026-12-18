# make venv | make style | make test | make precommit   (cần uv: https://docs.astral.sh/uv/)
PY_VERSION     := 3.11
VENV           := .venv
PYTHON         := $(VENV)/bin/python
STAMP          := $(VENV)/.installed
EXTRAS         := api,deploy,dev

MAIN_FOLDER    := .
TEST_FOLDER    := tests
IGNORE_FOLDERS := .venv mlruns data logs __pycache__ build dist ket-qua
# mỗi bản skill là một gói độc lập (các bản trùng tên module, cố ý giống nhau):
# mypy / pylint chạy riêng từng bản; black / isort / flake8 chạy chung
# script của skill đối soát, urd-audit chép từ skill gốc: không lint ở đây
SKILL_SCRIPTS  := $(filter-out examples/doi-soat-yeu-cau/% examples/tham-dinh-urd/%,$(wildcard examples/*/*/skills/*/*/scripts))
comma          := ,
empty          :=
space          := $(empty) $(empty)
IGNORE_BLACK   := /($(subst $(space),|,$(IGNORE_FOLDERS)))/
IGNORE_FLAKE8  := $(subst $(space),$(comma),$(IGNORE_FOLDERS))
IGNORE_ISORT   := $(foreach d,$(IGNORE_FOLDERS),--skip $(d))
IGNORE_PYTEST  := $(foreach d,$(IGNORE_FOLDERS),--ignore=$(d))
EXAMPLE_PY     := $(wildcard examples/*/*/*.py)
IGNORE_PYLINT  := skillops setup.py $(EXAMPLE_PY) $(TEST_FOLDER) --ignore=$(subst $(space),$(comma),$(IGNORE_FOLDERS))

.DEFAULT_GOAL := help
.PHONY: help venv check-uv check-python ensure-venv style test flake8 mypy pytest pylint \
	precommit hooks clean

help:  ## Liệt kê các lệnh
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  make %-9s %s\n", $$1, $$2}'

# luôn cài lại từ đầu: uv venv --clear xóa sạch .venv cũ rồi tạo mới
venv: check-uv  ## Tạo lại .venv từ đầu (Python 3.11, qua uv), cài -e ".[api,deploy,dev]"
	@echo "--- Tạo lại $(VENV) từ đầu bằng Python $(PY_VERSION) ---"
	uv venv --clear --python $(PY_VERSION) $(VENV)
	uv pip install --python $(PYTHON) -e ".[$(EXTRAS)]"
	@touch $(STAMP)
	@if git rev-parse --git-dir >/dev/null 2>&1; then $(VENV)/bin/pre-commit install; fi
	@echo "--- .venv sẵn sàng: $$($(PYTHON) -V) tại $(CURDIR)/$(VENV) (bật: source $(VENV)/bin/activate) ---"

check-uv:
	@command -v uv >/dev/null || { echo "Chưa có uv: curl -LsSf https://astral.sh/uv/install.sh | sh"; exit 1; }

# style / test không cài lại từ đầu: chỉ cài khi .venv chưa có, setup.py / requirements đổi,
# hoặc tạo lại khi .venv dùng Python khác 3.11 / được chép từ thư mục khác
ensure-venv: check-python $(STAMP)

# tạo lại .venv khi: dùng Python khác 3.11, hoặc được chép / chuyển từ thư mục khác
# (activate và shebang của các lệnh trong .venv/bin vẫn trỏ về thư mục cũ)
check-python: check-uv
	@if [ -x $(PYTHON) ] && [ "$$($(PYTHON) -c 'import sys; print("%d.%d" % sys.version_info[:2])')" != "$(PY_VERSION)" ]; then \
		echo "--- .venv đang dùng $$($(PYTHON) -V), tạo lại bằng Python $(PY_VERSION) ---"; \
		uv venv --clear --python $(PY_VERSION) $(VENV); rm -f $(STAMP); \
	elif [ -f $(VENV)/bin/activate ] && ! grep -qF "$(CURDIR)/$(VENV)" $(VENV)/bin/activate; then \
		echo "--- .venv được tạo ở thư mục khác, tạo lại tại $(CURDIR)/$(VENV) ---"; \
		uv venv --clear --python $(PY_VERSION) $(VENV); rm -f $(STAMP); fi

# chỉ cài lại khi setup.py hoặc file requirements thay đổi
$(STAMP): setup.py requirements.txt requirements-api.txt requirements-deploy.txt requirements-dev.txt
	@test -x $(PYTHON) || uv venv --python $(PY_VERSION) $(VENV)
	uv pip install --python $(PYTHON) -e ".[$(EXTRAS)]"
	@touch $@

style: ensure-venv  ## Format code: black + flake8 + isort
	@echo "--- Ignoring: $(IGNORE_FOLDERS) ---"
	$(PYTHON) -m black $(MAIN_FOLDER) --extend-exclude '$(IGNORE_BLACK)'
	$(PYTHON) -m flake8 $(MAIN_FOLDER) --exclude=$(IGNORE_FLAKE8)
	$(PYTHON) -m isort $(MAIN_FOLDER) $(IGNORE_ISORT)

test: flake8 mypy pytest pylint  ## flake8 + mypy + pytest + pylint (không cần MLflow server hay API key)

# các bước của make test (gọi riêng được: make flake8 / mypy / pytest / pylint)
flake8: ensure-venv
	$(PYTHON) -m flake8 $(MAIN_FOLDER) --exclude=$(IGNORE_FLAKE8)

mypy: ensure-venv
	$(PYTHON) -m mypy $(foreach d,$(IGNORE_FOLDERS) skills,--exclude '(^|/)$(d)/') $(MAIN_FOLDER)
	@for d in $(SKILL_SCRIPTS); do echo "mypy $$d"; $(PYTHON) -m mypy $$d || exit 1; done

pytest: ensure-venv
	$(PYTHON) -m pytest -s --durations=0 --disable-warnings $(TEST_FOLDER)/ $(IGNORE_PYTEST)

pylint: ensure-venv
	$(PYTHON) -m pylint $(IGNORE_PYLINT)
	@for d in $(SKILL_SCRIPTS); do echo "pylint $$d"; $(PYTHON) -m pylint $$d/*.py || exit 1; done

# --all-files của pre-commit bỏ qua file mới chưa `git add`: đưa cả file đó vào (trừ file bị ignore)
precommit: ensure-venv hooks  ## Chạy mọi hook pre-commit trên toàn bộ file (như lúc git commit)
	git ls-files -co --exclude-standard -z | xargs -0 $(VENV)/bin/pre-commit run --files

# cài git hook pre-commit (bỏ qua khi không phải git repo)
hooks: ensure-venv
	@if git rev-parse --git-dir >/dev/null 2>&1; then $(VENV)/bin/pre-commit install; fi

clean:  ## Xóa cache (giữ .venv)
	find . -path ./$(VENV) -prune -o -type d \( -name __pycache__ -o -name .pytest_cache -o -name .mypy_cache \) -print | xargs rm -rf
