// The one menu (#739): `templates/menu.html` draws it, this file opens and
// places it, everywhere in the window.
//
// Each menu is a `<details>` whose summary is a visible button, so it
// opens from the keyboard and by a click with no script at all, and every
// entry is a link or a form's button. This file only adds what a
// `<details>` cannot do on its own: right-click, one open at a time, a
// place inside the window, arrow keys, and Escape returning to the button.
// Nothing here composes a sentence.
(function () {
  var MARGIN = 8;

  function openMenus() {
    return document.querySelectorAll("details.menu[open]");
  }

  function itemsBox(menu) {
    return menu.querySelector(".menu-items");
  }

  function close(menu) {
    var items = itemsBox(menu);
    if (items && items.matches(":popover-open")) { items.hidePopover(); }
    menu.open = false;
  }

  function closeAll(except) {
    openMenus().forEach(function (menu) {
      if (menu !== except) { close(menu); }
    });
  }

  function itemsOf(menu) {
    return Array.prototype.filter.call(
      menu.querySelectorAll(".menu-items .item"),
      function (item) { return !item.disabled && item.offsetParent !== null; }
    );
  }

  // The menu a right-click on `target` opens: a tree row's own menu, which
  // is its child beside what it acts on, or the menu of the nearest element
  // marked `data-menu-host` (a hit's head). Elsewhere the browser's own
  // menu stays, so copying and looking a word up still work.
  function menuOf(target) {
    var row = target.closest("li.row, li.group, li[data-collection]");
    if (row) {
      var own = row.querySelector(":scope > details.menu");
      if (own) { return own; }
    }
    var host = target.closest("[data-menu-host]");
    return host ? host.querySelector("details.menu") : null;
  }

  // **Placed against the window, not its container.** The pane and the
  // results scroll, so they clip what overflows them, and a menu anchored
  // near an edge was cut off mid-word. Fixed at the pointer or under the
  // button, flipped above when it would pass the window's foot, and kept
  // inside both sides. Without a script it stays where the stylesheet puts
  // it, which still opens.
  function place(menu, point) {
    var items = menu.querySelector(".menu-items");
    var button = menu.querySelector("summary");
    if (!items || !button) { return; }
    var at = button.getBoundingClientRect();
    items.style.position = "fixed";
    items.style.right = "auto";
    items.style.bottom = "auto";
    var width = items.offsetWidth;
    var height = items.offsetHeight;
    var left = point ? point.x : at.right - width;
    var top = point ? point.y : at.bottom;
    if (top + height > window.innerHeight - MARGIN) {
      top = (point ? point.y : at.top) - height;
    }
    top = Math.max(MARGIN, Math.min(top, window.innerHeight - height - MARGIN));
    left = Math.max(MARGIN, Math.min(left, window.innerWidth - width - MARGIN));
    items.style.left = left + "px";
    items.style.top = top + "px";
    menu.dataset.buttonTop = String(at.top);
    menu.dataset.placed = top < at.top ? "above" : "below";
  }

  // **Opened and placed in one step, before the next frame is drawn.**
  // Left to the `<details>`, the menu was drawn where the stylesheet puts
  // it and placed by `toggle`, which fires after that frame: for the
  // length of its entry animation it showed there - outside the window at
  // its foot - and then jumped (measured, #739).
  //
  // **In the top layer.** A fixed box is placed against the window only
  // while no ancestor has a transform: a hit card in its entry animation
  // and the narrow window's pane drawer both have one, and a menu opened
  // in them was placed against them instead - off the window's edge. A
  // popover is drawn above everything and placed against the window
  // whatever its ancestors. It is made one here, so without a script the
  // `<details>` shows its entries as before.
  function openAt(menu, point) {
    closeAll(menu);
    menu.open = true;
    var items = itemsBox(menu);
    if (items && items.showPopover) {
      items.setAttribute("popover", "manual");
      if (!items.matches(":popover-open")) { items.showPopover(); }
    }
    place(menu, point);
    var first = itemsOf(menu)[0];
    if (first) { first.focus({ preventScroll: true }); }
  }

  document.addEventListener("contextmenu", function (event) {
    var menu = menuOf(event.target);
    if (!menu) { return; }
    event.preventDefault();
    openAt(menu, { x: event.clientX, y: event.clientY });
  });

  // The button's click - a press, Enter or Space - opens and places it in
  // one step; without a script the `<details>` opens by itself.
  document.addEventListener("click", function (event) {
    var button = event.target.closest && event.target.closest("details.menu > summary");
    if (!button) { return; }
    var menu = button.parentElement;
    event.preventDefault();
    if (menu.open) { close(menu); return; }
    openAt(menu, null);
  });

  // Anything else that opens one - an `open` set by another script - is
  // placed when `toggle` says so. `toggle` does not bubble, so it is caught
  // on the way down.
  document.addEventListener("toggle", function (event) {
    var menu = event.target;
    if (!menu.matches || !menu.matches("details.menu")) { return; }
    if (!menu.open) {
      delete menu.dataset.buttonTop;
      var items = itemsBox(menu);
      if (items && items.matches(":popover-open")) { items.hidePopover(); }
      return;
    }
    if (menu.dataset.buttonTop === undefined) { openAt(menu, null); }
  }, true);

  // A fixed menu would stay put while what it acts on scrolled away, so
  // it closes once its button has moved. Not on any scroll: opening a menu
  // changes the page's height, the browser's scroll anchoring answers with
  // a scroll event, and closing on that closed every menu as it opened.
  document.addEventListener("scroll", function () {
    openMenus().forEach(function (menu) {
      var button = menu.querySelector("summary");
      var was = Number(menu.dataset.buttonTop);
      if (!button || isNaN(was)) { return; }
      if (Math.abs(button.getBoundingClientRect().top - was) > 2) { close(menu); }
    });
  }, true);
  window.addEventListener("resize", function () { closeAll(null); });

  // Closed once focus leaves it, so it never covers whatever the keyboard
  // moved on to (the accessibility review, finding 8). Only when focus went
  // somewhere: a browser that does not focus a clicked button reports
  // nowhere, and closing then would take the entry away before its click
  // lands. A click is handled below.
  document.addEventListener("focusout", function (event) {
    var menu = event.target.closest && event.target.closest("details.menu");
    if (!menu || !menu.open) { return; }
    if (!event.relatedTarget || menu.contains(event.relatedTarget)) { return; }
    close(menu);
  });

  document.addEventListener("keydown", function (event) {
    var open = document.querySelector("details.menu[open]");
    if (!open) { return; }
    if (event.key === "Escape") {
      event.preventDefault();
      close(open);
      open.querySelector("summary").focus();
      return;
    }
    var items = itemsOf(open);
    if (!items.length || !open.contains(document.activeElement)) { return; }
    var at = items.indexOf(document.activeElement);
    var next = null;
    if (event.key === "ArrowDown") { next = items[(at + 1) % items.length]; }
    if (event.key === "ArrowUp") { next = items[(at - 1 + items.length) % items.length]; }
    if (event.key === "Home") { next = items[0]; }
    if (event.key === "End") { next = items[items.length - 1]; }
    if (next) { event.preventDefault(); next.focus(); }
  });

  // An entry chosen closes its menu, so a dialog it opened is not covered.
  document.addEventListener("click", function (event) {
    var menu = event.target.closest("details.menu");
    if (!menu) { closeAll(null); return; }
    if (event.target.closest(".menu-items a.item, .menu-items button.item")) {
      setTimeout(function () { close(menu); }, 0);
    }
  });
})();
