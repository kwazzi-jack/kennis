// The tag picker's list (#739 E): while a name is typed in the tag field,
// the tags in use that do not hold the last name typed are hidden, so the
// one meant is near the field; a ticked tag is never hidden. Without a
// script every tag shows. The check of what was typed is the server's
// (`/tags/check`), and this file composes no words.
(function () {
  function lastTyped(field) {
    var parts = field.value.split(",");
    return parts[parts.length - 1].trim().toLowerCase();
  }

  function filter(field) {
    var form = field.form;
    if (!form) { return; }
    var picker = form.querySelector(".tag-picker");
    if (!picker) { return; }
    var typed = lastTyped(field);
    var shown = 0;
    picker.querySelectorAll("li").forEach(function (row) {
      var box = row.querySelector("input[type=checkbox]");
      var keep = !typed || box.checked || box.value.indexOf(typed) !== -1;
      row.hidden = !keep;
      if (keep) { shown += 1; }
    });
    var none = picker.querySelector(".tag-picker-none");
    if (none) { none.hidden = shown !== 0; }
  }

  document.addEventListener("input", function (event) {
    var field = event.target;
    if (field.matches && field.matches("input.tag-names")) { filter(field); }
  });

  // Ticking a tag that the typed name was finding takes the name from the
  // field, so it is not sent twice and the list shows again. "Finding" is
  // the filter's own test above - the letters anywhere in the tag - or
  // `ain` stays typed after `gains` is ticked and is added as a tag.
  document.addEventListener("change", function (event) {
    var box = event.target;
    if (!box.matches || !box.matches(".tag-picker input[type=checkbox]")) { return; }
    var field = box.form && box.form.querySelector("input.tag-names");
    if (!field || !box.checked) { return; }
    if (lastTyped(field) && box.value.indexOf(lastTyped(field)) !== -1) {
      var parts = field.value.split(",");
      parts.pop();
      // Left ready for the next name, so the whole list shows again.
      field.value = parts.length ? parts.join(",") + ", " : "";
      field.dispatchEvent(new Event("input", { bubbles: true }));
    }
  });
})();
