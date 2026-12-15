"""파일에 남는 체크포인터: 서버를 다시 켜도 승인 대기 중이던 실행을 이어서 끝낼 수 있게.

langgraph 의 InMemorySaver 와 같게 동작하고, 바뀔 때마다 통째로 파일(pickle)에 쓴다.
실행이 끝나면 delete_thread 로 지우므로 파일은 '아직 안 끝난 실행'만큼만 커진다.
로컬 한 대에서 한 프로세스가 쓰는 용도다 (여러 프로세스가 같은 파일을 쓰면 안 됨).
"""

from __future__ import annotations

import os
import pickle
import threading
from pathlib import Path
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver


class FileSaver(InMemorySaver):
    def __init__(self, path: Path) -> None:
        super().__init__()
        self.path = Path(path)
        self._file_lock = threading.Lock()
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            data = pickle.loads(self.path.read_bytes())
        except Exception:  # 깨진 파일이면 버리고 새로 시작 (승인 대기만 사라짐)
            return
        for thread, namespaces in data.get("storage", {}).items():
            for ns, checkpoints in namespaces.items():
                self.storage[thread][ns].update(checkpoints)
        self.writes.update(data.get("writes", {}))
        self.blobs.update(data.get("blobs", {}))

    def _save(self) -> None:
        with self._file_lock:
            data = {
                "storage": {
                    t: {ns: dict(c) for ns, c in v.items()} for t, v in self.storage.items()
                },
                "writes": dict(self.writes),
                "blobs": dict(self.blobs),
            }
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_bytes(pickle.dumps(data))
            os.replace(tmp, self.path)

    def put(self, *args: Any, **kw: Any):
        out = super().put(*args, **kw)
        self._save()
        return out

    def put_writes(self, *args: Any, **kw: Any) -> None:
        super().put_writes(*args, **kw)
        self._save()

    def delete_thread(self, thread_id: str) -> None:
        super().delete_thread(thread_id)
        self._save()
