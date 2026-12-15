"""Chat model offline, chạy không cần API key.

Hành xử giống một LLM tuân thủ skill:
- lượt 1: gọi tool `read_file` đọc SKILL.md (progressive disclosure của deepagents);
- lượt 2: gọi tool `execute` chạy script `scripts/<file>.py` mà SKILL.md hướng dẫn,
  truyền văn bản qua `--text`;
- lượt 3: trả về JSON mà script in ra.
Nhờ vậy sửa SKILL.md, script hay file dữ liệu (assets/) của skill đều làm kết quả eval
thay đổi thật sự.
"""

import json
import posixpath
import re
import shlex
from collections.abc import Iterator

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.messages.tool import tool_call_chunk
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult

from skillops.utils import LogManager

log = LogManager().get_logger(__name__)

READ_SKILL_ID = "call_read_skill"
RUN_SCRIPT_ID = "call_run_script"


class OfflineSkillModel(BaseChatModel):
    """Model giả lập, không cần API key: làm đúng các bước SKILL.md yêu cầu.

    Lượt 1 đọc SKILL.md, lượt 2 chạy script SKILL.md chỉ tới với văn bản
    của người dùng, lượt 3 trả JSON mà script in ra.
    """

    @property
    def _llm_type(self) -> str:
        """Tên loại model cho LangChain."""
        return "offline-skill-follower"

    @staticmethod
    def _text(content) -> str:
        """Nội dung message thành chuỗi (content có thể là list block)."""
        if isinstance(content, str):
            return content
        return "".join(
            b.get("text", "") if isinstance(b, dict) else str(b) for b in content
        )

    def bind_tools(self, tools, **kwargs):
        """Không cần gắn tool: model tự sinh tool call theo tên."""
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        """Sinh message tiếp theo theo trạng thái hội thoại."""
        return ChatResult(
            generations=[ChatGeneration(message=self._next_message(messages))]
        )

    def _stream(
        self, messages, stop=None, run_manager=None, **kwargs
    ) -> Iterator[ChatGenerationChunk]:
        """Trả cả câu trả lời trong một chunk (tool call thành tool_call_chunks)."""
        msg = self._next_message(messages)
        chunks = [
            tool_call_chunk(
                name=tc["name"], args=json.dumps(tc["args"]), id=tc["id"], index=i
            )
            for i, tc in enumerate(msg.tool_calls)
        ]
        chunk = AIMessageChunk(content=msg.content, tool_call_chunks=chunks)
        yield ChatGenerationChunk(message=chunk)

    # ---------- các lượt ----------
    def _next_message(self, messages: list[BaseMessage]) -> AIMessage:
        """Chọn lượt tiếp theo: đọc SKILL.md, chạy script hoặc trả lời."""
        last_tool = next(
            (m for m in reversed(messages) if isinstance(m, ToolMessage)), None
        )
        skill_md = next(
            (
                self._text(m.content)
                for m in reversed(messages)
                if isinstance(m, ToolMessage) and "name:" in self._text(m.content)
            ),
            None,
        )
        if last_tool is not None and last_tool.tool_call_id == RUN_SCRIPT_ID:
            return self._answer(last_tool)
        if skill_md is None:
            return self._read_skill(messages)
        if script := re.search(r"scripts/[\w\-]+\.py", skill_md):
            return self._run_script(messages, script.group(0))
        log.warning("model.offline.no_script", "SKILL.md không chỉ tới script nào")
        return AIMessage(
            content=(
                "SKILL.md không chỉ tới script nào trong scripts/, không xử lý được."
            )
        )

    def _answer(self, tool_msg: ToolMessage) -> AIMessage:
        """Trả JSON trong output của script (không có JSON thì trả nguyên văn)."""
        out = self._text(tool_msg.content)
        match = re.search(r"\{.*\}", out, re.S)
        log.debug("model.offline.step", "Trả kết quả của script", step="answer")
        return AIMessage(content=match.group(0) if match else out)

    def _read_skill(self, messages: list[BaseMessage]) -> AIMessage:
        """Tool call read_file tới SKILL.md có trong system prompt."""
        system = "\n".join(
            self._text(m.content) for m in messages if isinstance(m, SystemMessage)
        )
        found = re.search(r"(/skills/[\w\-/]+/SKILL\.md)", system)
        if found is None:
            raise ValueError("System prompt không có đường dẫn /skills/.../SKILL.md")
        path = found.group(1)
        log.debug("model.offline.step", "Đọc SKILL.md", step="read_skill", path=path)
        call = {"name": "read_file", "args": {"file_path": path}, "id": READ_SKILL_ID}
        return AIMessage(content="", tool_calls=[call])

    def _run_script(self, messages: list[BaseMessage], script: str) -> AIMessage:
        """Tool call execute chạy script với văn bản của người dùng."""
        user = next(
            self._text(m.content) for m in messages if isinstance(m, HumanMessage)
        )
        skill_md_path = next(
            tc["args"]["file_path"]
            for m in messages
            if isinstance(m, AIMessage)
            for tc in m.tool_calls
            if tc["id"] == READ_SKILL_ID
        )
        skill_dir = posixpath.dirname(skill_md_path)
        command = f"python {skill_dir}/{script} --text {shlex.quote(user)}"
        log.debug(
            "model.offline.step",
            "Gọi script của skill",
            step="run_script",
            script=script,
        )
        call = {"name": "execute", "args": {"command": command}, "id": RUN_SCRIPT_ID}
        return AIMessage(content="", tool_calls=[call])
