"""Chat model offline, chạy không cần API key.

Hành xử giống một LLM tuân thủ skill:
- lượt 1: gọi tool `read_file` đọc SKILL.md (progressive disclosure của deepagents);
- lượt 2: gọi tool `execute` chạy script `scripts/<file>.py` mà SKILL.md hướng dẫn, truyền văn bản qua `--text`;
- lượt 3: trả về JSON mà script in ra.
Nhờ vậy sửa SKILL.md, script hay file dữ liệu (assets/) của skill đều làm kết quả eval thay đổi thật sự.
"""

import posixpath
import re
import shlex

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from skillops.utils import get_logger

log = get_logger(__name__)


def _text(content) -> str:
    if isinstance(content, str):
        return content
    return "".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in content)


class OfflineSkillModel(BaseChatModel):  # pylint: disable=abstract-method  # _stream là tùy chọn
    @property
    def _llm_type(self) -> str:
        return "offline-skill-follower"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        user = next(_text(m.content) for m in messages if isinstance(m, HumanMessage))
        last_tool = next((m for m in reversed(messages) if isinstance(m, ToolMessage)), None)
        skill_md = next(
            (
                _text(m.content)
                for m in reversed(messages)
                if isinstance(m, ToolMessage) and "name:" in _text(m.content)
            ),
            None,
        )

        if last_tool is not None and last_tool.tool_call_id == "call_run_script":
            out = _text(last_tool.content)
            match = re.search(r"\{.*\}", out, re.S)
            msg = AIMessage(content=match.group(0) if match else out)
            log.debug("model.offline.step", "Trả kết quả của script", step="answer")
        elif skill_md is None:
            system = "\n".join(_text(m.content) for m in messages if isinstance(m, SystemMessage))
            found = re.search(r"(/skills/[\w\-/]+/SKILL\.md)", system)
            if found is None:
                raise ValueError("System prompt không có đường dẫn /skills/.../SKILL.md")
            path = found.group(1)
            msg = AIMessage(
                content="", tool_calls=[{"name": "read_file", "args": {"file_path": path}, "id": "call_read_skill"}]
            )
            log.debug("model.offline.step", "Đọc SKILL.md", step="read_skill", path=path)
        elif script := re.search(r"scripts/[\w\-]+\.py", skill_md):
            skill_md_path = next(
                tc["args"]["file_path"]
                for m in messages
                if isinstance(m, AIMessage)
                for tc in m.tool_calls
                if tc["id"] == "call_read_skill"
            )
            command = f"python {posixpath.dirname(skill_md_path)}/{script.group(0)} --text {shlex.quote(user)}"
            msg = AIMessage(
                content="", tool_calls=[{"name": "execute", "args": {"command": command}, "id": "call_run_script"}]
            )
            log.debug("model.offline.step", "Gọi script của skill", step="run_script", script=script.group(0))
        else:
            msg = AIMessage(content="SKILL.md không chỉ tới script nào trong scripts/, không xử lý được.")
            log.warning("model.offline.no_script", "SKILL.md không chỉ tới script nào")
        return ChatResult(generations=[ChatGeneration(message=msg)])
