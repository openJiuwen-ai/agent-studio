"""update_dl_in_sql must not reuse or mutate its create_dl payload."""

import os

# Importing the repositories pulls in Settings, whose DB_TYPE has no default.
os.environ.setdefault("DB_TYPE", "none")

from openjiuwen_studio.core.manager.repositories.jiuwen_base_repository import JiuwenBaseRepository
from openjiuwen_studio.schemas.common import ResponseModel


class _FakeModel:
    pass


class _RecordingRepository(JiuwenBaseRepository):
    """A subclass, so the protected lookup is overridden, not patched from outside."""

    def __init__(self) -> None:
        super().__init__(None, _FakeModel)
        self.created: list[dict] = []

    def _find_dl_in_sql(self, find_id):
        return ResponseModel(code=404, message="not found")

    def register_dl_in_sql(self, find_id, dl):
        self.created.append(dict(dl))
        return ResponseModel(code=200, message="ok")


def _repository_with_recording_create() -> tuple[_RecordingRepository, list[dict]]:
    repository = _RecordingRepository()
    return repository, repository.created


def test_consecutive_creates_do_not_share_the_default_create_dl():
    repository, created = _repository_with_recording_create()

    repository.update_dl_in_sql({"id": 1}, {"name": "first", "owner": "A"})
    repository.update_dl_in_sql({"id": 2}, {"name": "second"})

    assert created == [
        {"name": "first", "owner": "A"},
        {"name": "second"},
    ]


def test_caller_supplied_create_dl_is_not_mutated():
    repository, created = _repository_with_recording_create()
    create_dl = {"kind": "tool"}

    repository.update_dl_in_sql({"id": 1}, {"name": "first"}, create_dl=create_dl)

    assert create_dl == {"kind": "tool"}
    assert created == [{"name": "first", "kind": "tool"}]
