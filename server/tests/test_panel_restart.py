"""What the panel shows after a container restart (display/persistence.py)."""

import os

import pytest

import library
from cache.disk import DiskCache
from display import persistence, state
from library import db


def _recipe(title, servings="4"):
    return {
        "title": title, "total_time": 10, "servings": servings, "lang": "fr",
        "ingredients": ["500 g de farine"],
        "instructions": [{"type": "step", "text": "Mélanger."}],
    }


@pytest.fixture
def restart(test_db, tmp_path, monkeypatch):
    """Wire persistence up as main.py does; the returned function drops the
    in-memory state and boots again."""
    def _boot():
        monkeypatch.setattr(persistence, "_unsaved", DiskCache(str(tmp_path / "unsaved.json")))
        monkeypatch.setattr(state, "_change_listener", persistence.persist_current)
        persistence.restore_on_startup()

    def _restart():
        monkeypatch.setattr(state, "_change_listener", None)
        state.clear()
        _boot()

    _restart()
    yield _restart
    monkeypatch.setattr(state, "_change_listener", None)
    state.clear()


def _push_saved(title="Enregistrée"):
    rid = library.upsert_recipe("https://a.ch/1", _recipe(title), source="A")
    library.save_recipe(rid)
    state.set_recipe(_recipe(title), recipe_id=rid, url="https://a.ch/1")
    return rid


def _push_unsaved():
    state.set_recipe(_recipe("Purée d'été"), url="https://fooby.ch/fr/recettes/1/x", servings=8)


def test_unsaved_recipe_survives_restarts(restart):
    _push_saved()
    _push_unsaved()
    before = state.get()
    for _ in range(2):
        restart()
        after = state.get()
        for key in ("title", "url", "recipe_id", "servings", "content_hash"):
            assert after[key] == before[key], key
    # A restart is not a cook.
    assert state.consume_pending_displayed_bump() is None


def test_saved_recipe_replaces_the_unsaved_one(restart):
    _push_unsaved()
    rid = _push_saved()
    restart()
    assert state.get()["recipe_id"] == rid


def test_cleared_panel_stays_clear(restart):
    _push_unsaved()
    state.clear()
    restart()
    assert state.get()["type"] == "idle"


def test_unrenderable_unsaved_recipe_falls_back_to_the_saved_one(restart):
    rid = _push_saved()
    persistence._unsaved.set("recipe", {"recipe": "junk", "url": None})
    restart()
    assert state.get()["recipe_id"] == rid
    assert persistence._unsaved.get("recipe") is None


def test_unsaved_push_leaves_the_database_untouched(restart):
    """The daily pick must not make the backup think the library changed."""
    _push_saved()
    os.utime(db.DB_PATH, (1, 1))
    _push_unsaved()
    restart()
    assert os.path.getmtime(db.DB_PATH) == 1
