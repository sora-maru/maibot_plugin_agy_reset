import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from .models import PluginState


class StateStore:
    def __init__(self, path: Path):
        self.path = path

    def load(self) -> PluginState:
        try:
            return PluginState.model_validate_json(self.path.read_bytes())
        except FileNotFoundError:
            return PluginState()

    def save(self, state: PluginState) -> None:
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
