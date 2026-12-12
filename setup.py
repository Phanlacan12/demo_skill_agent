"""Đóng gói thư viện skillops.

pip install -e .            # lõi: config, agent, eval, registry, CLI
pip install -e ".[api]"     # thêm SkillAPI (fastapi, uvicorn): serve
pip install -e ".[api,deploy]"      # thêm gateway, deploy blue-green / canary (redis)
pip install -e ".[api,deploy,dev]"  # thêm công cụ dev (make style / make test)
"""

import re
from pathlib import Path

from setuptools import find_packages, setup


class PackageInfo:
    """Đọc thông tin đóng gói từ file trong repo, không import skillops lúc build."""

    HERE = Path(__file__).resolve().parent
    VERSION_RE = re.compile(r'^__version__ = "([^"]+)"', re.M)

    @classmethod
    def requirements(cls, name: str) -> list[str]:
        """Đọc file requirements, bỏ dòng trống, comment và dòng -r / -e."""
        lines = (cls.HERE / name).read_text(encoding="utf-8").splitlines()
        return [
            line.split("#", 1)[0].strip()
            for line in lines
            if line.strip() and not line.lstrip().startswith(("#", "-"))
        ]

    @classmethod
    def version(cls) -> str:
        """Lấy __version__ trong skillops/__init__.py."""
        init = cls.HERE / "skillops" / "__init__.py"
        match = cls.VERSION_RE.search(init.read_text(encoding="utf-8"))
        if match is None:
            raise RuntimeError(f"Không tìm thấy __version__ trong {init}")
        return match.group(1)

    @classmethod
    def readme(cls) -> str:
        """Nội dung README.md làm long_description."""
        return (cls.HERE / "README.md").read_text(encoding="utf-8")


setup(
    name="skillops",
    version=PackageInfo.version(),
    description=(
        "Quản lý phiên bản skill của AI agent trên MLflow Skill Registry: "
        "eval, gate, promote, serve, deploy blue-green / canary qua gateway"
    ),
    long_description=PackageInfo.readme(),
    long_description_content_type="text/markdown",
    python_requires=">=3.11",
    packages=find_packages(include=["skillops", "skillops.*"]),
    include_package_data=True,
    install_requires=PackageInfo.requirements("requirements.txt"),
    extras_require={
        "api": PackageInfo.requirements("requirements-api.txt"),
        "deploy": PackageInfo.requirements("requirements-deploy.txt"),
        "dev": PackageInfo.requirements("requirements-dev.txt"),
    },
    entry_points={
        "console_scripts": ["skillops=skillops.cli:SkillOpsCLI.main"],
    },
    classifiers=[
        "Programming Language :: Python :: 3.11",
        "Private :: Do Not Upload",
    ],
)
