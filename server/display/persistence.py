"""Persist and restore the e-ink panel state across container restarts.

Sits ABOVE `library` and `display_state` in the import layering: the
library layer owns the SQLite row (`display_panel`), this module owns
the unsaved recipe's JSON file (`panel_unsaved.json`), `display_state`
owns the in-memory pages and emits lightweight change notifications,
and this module bridges the two by translating those notifications
into writes and rebuilding `display_state` from them at boot.

Splitting persistence out of `display_state` is what lets
`display_state` stay a pure in-memory module — no `import library`
lurking inside a function body to dodge a cycle.

Persistence policy (BUG-5 invariant — DO NOT change without a paired
test):

  - SAVED recipe active (`_state.type == "recipe"` AND `recipe_id is
    not None`)  → mirror (recipe_id, page, servings, multiplier) onto the
    singleton row, forget any unsaved recipe.
  - Explicitly idle (`_state.type == "idle"`)            → delete both.
  - Unsaved push (`_state.type == "recipe"` AND `recipe_id is None`)
                                                          → store the
    parsed recipe itself in the JSON file, so a restart needs no refetch
    or LLM call. The row stays as it is: restore falls back to it if the
    unsaved recipe can't be rendered.

The unsaved recipe lives outside the database on purpose. The daily Fooby
pick is one, and the backup's dirty check goes by the DB file's mtime, so
a DB write here would upload an unchanged library every single day.
"""

import logging

from cache.disk import DiskCache
from display import state as display_state
import library

log = logging.getLogger(__name__)

_UNSAVED_KEY = "recipe"
_unsaved = DiskCache("panel_unsaved.json")


def _forget_unsaved() -> None:
    if _unsaved.get(_UNSAVED_KEY) is not None:
        _unsaved.set(_UNSAVED_KEY, None)


def persist_current() -> None:
    """Mirror the current in-memory display state to disk.

    Called from display_state after every state mutation
    (set_recipe / clear). Wrapped in a try/except so a DB
    hiccup never takes down the in-memory display flow that just
    succeeded.
    """
    try:
        state = display_state.get()
        recipe_id = state.get("recipe_id")
        if state.get("type") == "recipe" and recipe_id is not None:
            # Persist only the recipe identity (DES-D). The web-preview
            # page is meaningless to the device — it tracks its own page —
            # so we always store page 1 rather than the last browser
            # preview page, which would otherwise make a restart re-render
            # the panel on whatever page the browser happened to land on.
            library.set_panel_state(
                recipe_id, 1,
                servings=state.get("servings"), multiplier=state.get("multiplier"),
            )
            _forget_unsaved()
        elif state.get("type") == "idle":
            library.clear_panel_state()
            _forget_unsaved()
        elif state.get("type") == "recipe":
            _unsaved.set(_UNSAVED_KEY, display_state.get_recipe_inputs())
    except Exception:
        log.exception("Failed to persist panel state")


def _restore_unsaved() -> bool:
    """Re-render the unsaved recipe that was on the panel, if any. Returns
    False when there is none or it can't be rendered, in which case it is
    forgotten so it doesn't fail again on every restart."""
    inputs = _unsaved.get(_UNSAVED_KEY)
    if inputs is None:
        return False
    try:
        display_state.set_recipe(
            inputs["recipe"],
            url=inputs.get("url"),
            servings=inputs.get("servings"),
            multiplier=inputs.get("multiplier"),
            count_display=False,
        )
    except Exception:
        log.exception("Failed to restore the unsaved panel recipe")
        _forget_unsaved()
        return False
    log.info("Restored panel: unsaved recipe title=%r", display_state.get()["title"])
    return True


def restore_on_startup() -> None:
    """At server boot, re-render whatever was last on the panel.

    An unsaved recipe wins, since it is only stored while it is the active
    one. Otherwise reads the `display_panel` singleton row, looks up the recipe, and
    calls `display_state.set_recipe` to rebuild the in-memory pages.
    The rebuild is silent (count_display=False) so it doesn't look like
    a fresh cook (BUG-2), and it always lands on page 1 since the device
    tracks its own page (DES-D). A stale row (recipe was deleted while
    the server was down) is cleared. Failures are logged and swallowed —
    the panel comes back idle in the worst case, never crashes startup.
    On any restore failure the persisted row is cleared so a stuck
    recipe (e.g. missing font after upgrade) doesn't retry and fail on
    every container restart.
    """
    try:
        if _restore_unsaved():
            return
        persisted = library.get_panel_state()
        if not persisted:
            return
        row = library.get_recipe(persisted["recipe_id"])
        if row is None:
            log.info(
                "Persisted panel recipe id=%s is gone — clearing stale state",
                persisted["recipe_id"],
            )
            library.clear_panel_state()
            return
        # Silent rebuild (BUG-2): count_display=False so restoring the
        # panel doesn't arm a displayed bump and get mis-counted as a
        # cook on the next device /image fetch. set_recipe always lands
        # on page 1, which is exactly what we want now (DES-D) — the
        # device tracks its own page, so we no longer restore the
        # last web-preview page.
        display_state.set_recipe(
            row["recipe"],
            recipe_id=row["id"],
            url=row["url"],
            servings=persisted.get("servings"),
            multiplier=persisted.get("multiplier"),
            count_display=False,
        )
        state = display_state.get()
        log.info(
            "Restored panel: recipe_id=%s title=%r page=%d/%d",
            row["id"], row["title"], state["page"], state["total_pages"],
        )
    except Exception:
        log.exception("Failed to restore persisted panel state")
        # Clear the persisted row so we don't retry the same broken
        # restore (e.g. a font removed since save time keeps raising
        # in _render_pages) on every container restart.
        try:
            library.clear_panel_state()
            log.info("Cleared persisted panel state after restore failure")
        except Exception:
            log.exception("Failed to clear persisted panel state after restore failure")
