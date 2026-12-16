"""실행 중 모든 도구 호출을 남기는 콜백.

메시지 목록에는 메인 에이전트의 호출(`task`)만 남고, 하위 에이전트가 한 검색·계산·저장은 빠진다.
LangChain 콜백은 하위 에이전트 실행까지 전파되므로, 여기서 도구 시작·끝·오류를 받아
"누가(어느 에이전트가) 무엇을 어떤 입력으로 불렀고 무엇을 받았는지"를 순서대로 기록한다.
LangSmith 키가 없어도 실행 기록(runs/*.jsonl)만으로 근거를 따라갈 수 있게 하는 것이 목적이다.
"""

from __future__ import annotations

import json
import threading
import time
from typing import Any
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler

MAIN = "main"
MAIN_AGENT_NAME = "restaurant-owner-agent"  # core/agent.py 의 메인 에이전트 이름
# 도구 함수에 주입되는 실행 문맥. 입력 기록에서 뺀다.
_INJECTED = {"runtime", "state", "tool_call_id", "config", "store", "callbacks"}
MAX_TEXT = 600


def _clip(text: str, limit: int = MAX_TEXT) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[:limit] + f"… ({len(text)}자 중 {limit}자)"


def _jsonable(value: Any) -> Any:
    try:
        json.dumps(value, ensure_ascii=False)
        return value
    except (TypeError, ValueError):
        return _clip(str(value), 200)


def _args(inputs: dict[str, Any] | None, input_str: str) -> dict[str, Any]:
    if isinstance(inputs, dict):
        return {k: _jsonable(v) for k, v in inputs.items() if k not in _INJECTED}
    return {"input": _clip(input_str, 300)}


def _key(name: str, agent: str, args: dict[str, Any]) -> str:
    return json.dumps([name, agent, args], ensure_ascii=False, sort_keys=True, default=str)


def _output_text(output: Any) -> str:
    """ToolMessage·Command·문자열 등 도구 결과에서 사람이 읽을 본문만 꺼낸다."""
    content = getattr(output, "content", None)
    if content is None:
        update = getattr(output, "update", None)  # langgraph Command
        if isinstance(update, dict) and update.get("messages"):
            content = getattr(update["messages"][-1], "content", update["messages"][-1])
        else:
            content = output
    if isinstance(content, list):  # 블록 목록이면 text 만
        content = " ".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in content)
    if not isinstance(content, str):
        try:
            content = json.dumps(content, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            content = str(content)
    return _clip(content)


def _agent_name(metadata: dict[str, Any] | None) -> str | None:
    """도구를 부른 에이전트 이름. 메인 에이전트면 MAIN, 알 수 없으면 None."""
    name = (metadata or {}).get("lc_agent_name")
    if not name:
        return None
    return MAIN if name == MAIN_AGENT_NAME else str(name)


class ToolTrace(BaseCallbackHandler):
    """도구 호출을 시작 순서대로 모은다. 승인 대기 후 재개해도 같은 인스턴스를 계속 쓴다."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self._parents: dict[UUID, UUID | None] = {}
        self._agent_of_task: dict[UUID, str] = {}  # task 도구 run_id → 하위 에이전트 이름
        self._open: dict[UUID, tuple[dict[str, Any], float]] = {}
        # 승인 대기로 멈춘 호출. 재개하면 같은 도구가 같은 입력으로 다시 시작되므로 기존 항목을 이어 쓴다.
        self._waiting: dict[str, dict[str, Any]] = {}
        # 사장님이 승인한 도구 이름. 이 도구의 결과는 자르지 않고 call["result"] 에 둔다 (결과물 만들기용)
        self.keep_full: set[str] = set()
        self._lock = threading.Lock()

    # 부모 관계는 체인·모델 실행에서도 받아야 도구가 어느 task 아래인지 알 수 있다
    def on_chain_start(self, serialized, inputs, *, run_id, parent_run_id=None, **kw) -> None:
        self._parents[run_id] = parent_run_id

    def on_chat_model_start(self, serialized, messages, *, run_id, parent_run_id=None, **kw):
        self._parents[run_id] = parent_run_id

    def on_llm_start(self, serialized, prompts, *, run_id, parent_run_id=None, **kw) -> None:
        self._parents[run_id] = parent_run_id

    def _agent(self, run_id: UUID) -> str:
        seen = set()
        node = self._parents.get(run_id)
        while node is not None and node not in seen:
            seen.add(node)
            if node in self._agent_of_task:
                return self._agent_of_task[node]
            node = self._parents.get(node)
        return MAIN

    def on_tool_start(
        self,
        serialized: dict[str, Any],
        input_str: str,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        inputs: dict[str, Any] | None = None,
        **kw: Any,
    ) -> None:
        name = (serialized or {}).get("name") or kw.get("name") or "tool"
        args = _args(inputs, input_str)
        with self._lock:
            self._parents[run_id] = parent_run_id
            if name == "task":
                self._agent_of_task[run_id] = str(args.get("subagent_type") or "subagent")
            # 실제 모델은 도구를 여러 개 한꺼번에 부르면 도구 실행의 부모 체인 콜백이 오지 않아
            # 부모를 따라 올라가지 못한다. LangChain 이 붙여 주는 에이전트 이름을 먼저 쓴다.
            agent = _agent_name(kw.get("metadata")) or self._agent(run_id)
            key = _key(name, agent, args)
            call = self._waiting.pop(key, None)
            if call is None:
                call = {"name": name, "agent": agent, "args": args}
                self.calls.append(call)
            call["status"] = "running"
            call.pop("error", None)
            self._open[run_id] = (call, time.monotonic())

    def _finish(self, run_id: UUID, status: str, text: str) -> None:
        with self._lock:
            opened = self._open.pop(run_id, None)
        if not opened:
            return
        call, started = opened
        call["status"] = status
        call["ms"] = call.get("ms", 0) + round((time.monotonic() - started) * 1000)
        if status == "interrupted":
            with self._lock:
                self._waiting[_key(call["name"], call["agent"], call["args"])] = call
            return
        call["output" if status == "ok" else "error"] = text

    def waiting_agent(self) -> str:
        """승인 대기 중인 하위 에이전트 이름 (없으면 main)."""
        for call in self._waiting.values():
            if call["name"] == "task":
                return str(call["args"].get("subagent_type") or "subagent")
        return MAIN

    def add_decision(self, name: str, args: dict[str, Any], agent: str, decision: dict) -> None:
        """승인 요청에 대한 결정. 거절된 행동은 도구가 실행되지 않으므로 여기서 남긴다."""
        if decision.get("type") == "approve":
            return
        self.calls.append(
            {
                "name": name,
                "agent": agent,
                "args": _jsonable(args),
                "status": "rejected",
                "output": decision.get("message", ""),
            }
        )

    def on_tool_end(self, output: Any, *, run_id: UUID, **kw: Any) -> None:
        with self._lock:
            opened = self._open.get(run_id)
        if opened and opened[0]["name"] in self.keep_full:
            content = getattr(output, "content", output)
            opened[0]["result"] = content if isinstance(content, str | dict) else str(content)
        self._finish(run_id, "ok", _output_text(output))

    def on_tool_error(self, error: BaseException, *, run_id: UUID, **kw: Any) -> None:
        # 승인 대기(interrupt)도 예외로 들어온다: 오류가 아니라 대기로 표시
        if type(error).__name__ == "GraphInterrupt":
            self._finish(run_id, "interrupted", "")
        else:
            self._finish(run_id, "error", _clip(f"{type(error).__name__}: {error}", 300))
