// Show a setting's reset button while its field differs from the default
// (#666, #726).
//
// The button asks the server, through htmx, to redraw the section with its
// setting at the default; nothing is written until Save. Without htmx it
// would do nothing, so the server draws it hidden, for every setting that
// can go back, and this shows it while the field differs from its
// `data-default` - compared as `unsaved.js` compares with `data-saved`: a
// box by whether it is ticked, a number as a number, anything else as its
// text. Drawn only when the saved value differed, a field typed in or
// emptied over a saved default had no way back. Nothing here composes a
// word.
(function () {
  function differs(field) {
    var preset = field.dataset["default"];
    if (field.type === "checkbox") {
      return (field.checked ? "true" : "false") !== preset;
    }
    if (field.type === "number" && field.value !== "" && preset !== "") {
      return Number(field.value) !== Number(preset);
    }
    return field.value !== preset;
  }

  function update(button) {
    var row = button.closest(".setting");
    var field = row && row.querySelector("[data-default]");
    button.hidden = !field || !differs(field);
  }

  function updateWithin(root) {
    if (!window.htmx || !root.querySelectorAll) { return; }
    root.querySelectorAll(".setting-reset").forEach(update);
  }

  function onEdit(event) {
    var row = event.target.closest && event.target.closest(".setting");
    var button = row && row.querySelector(".setting-reset");
    if (button && window.htmx) { update(button); }
  }

  document.addEventListener("input", onEdit);
  document.addEventListener("change", onEdit);
  updateWithin(document);
  document.body.addEventListener("htmx:afterSwap", function (event) {
    updateWithin((event.detail && event.detail.target) || document);
  });
})();
