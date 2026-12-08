"""What a dialog's tag picker posts (#50 item 4, #739 E), read the same
way by the tag dialog and both annotation dialogs.

The picker sends every tag ticked and the typed field under one name, so a
form posted without a script is read as one posted with it.
"""

from __future__ import annotations

from kennis.context import existing_corpus
from kennis.engine.tags import tag_name
from kennis.gui.responses import PostedForm
from kennis.gui.tagged import present_bundles


def names_posted(form: PostedForm, field: str) -> tuple[str, ...]:
    """Every tag a picker's form sent under `field` - each ticked box, and
    the typed field split at its commas - folded, each once, blanks left
    out. A name both ticked and typed is one name."""
    return tuple(
        dict.fromkeys(
            tag_name(part.strip())
            for value in form.getlist(field)
            for part in str(value).split(",")
            if part.strip()
        )
    )


def colour_new_tags(form: PostedForm, new_names: list[str]) -> None:
    """Give the tags a form just created the colour chosen beside them;
    `auto`, or none sent, leaves each its name's colour. A tag already in
    use is never recoloured from a dialog that only offered new ones."""
    from kennis.tagging import colour_tags

    colour = str(form.get("colour") or "auto")
    if colour == "auto" or not new_names:
        return
    colour_tags(existing_corpus(), new_names, colour, present_bundles())


__all__ = ["colour_new_tags", "names_posted"]
