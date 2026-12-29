import os
import threading
from pathlib import Path
from tempfile import NamedTemporaryFile

from .models import PluginState


class StateStore:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        self.last_written_seq = 0

    def load(self) -> PluginState:
        try:
            return PluginState.model_validate_json(self.path.read_bytes())
        except FileNotFoundError:
            return PluginState()

    def save(self, state: PluginState, seq: int | None = None) -> None:
        with self._lock:
            if seq is None:
                seq = self.last_written_seq + 1
            if seq <= self.last_written_seq:
                return
            self._replace(state)
            self.last_written_seq = seq

    def _replace(self, state: PluginState) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = NamedTemporaryFile(dir=self.path.parent, delete=False)
        try:
            with temporary:
                temporary.write(state.model_dump_json().encode("utf-8"))
                temporary.flush()
                os.fsync(temporary.fileno())
            os.replace(temporary.name, self.path)
        finally:
            Path(temporary.name).unlink(missing_ok=True)
