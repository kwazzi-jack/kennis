// A figure's frame says whether its image arrived (#735). The renderer
// draws every image in `.figure-frame[data-figure-state="loading"]` with
// its failure sentence beside it, hidden; this only moves the state, and
// the stylesheet shows the spinner, the image or the sentence by it.
//
// An image already complete when this runs - from the cache, or loaded
// before the script - is settled at once, because its `load` has fired.
// `naturalWidth` is 0 for one that completed by failing.
function settleFigures(root) {
  root.querySelectorAll('.figure-frame[data-figure-state="loading"]').forEach(function (frame) {
    var image = frame.querySelector("img");
    if (!image) { return; }
    function settle(state) {
      frame.dataset.figureState = state;
      var failed = frame.querySelector(".figure-failed");
      if (failed) { failed.hidden = state !== "failed"; }
    }
    if (image.complete && image.currentSrc) {
      settle(image.naturalWidth > 0 ? "loaded" : "failed");
      return;
    }
    image.addEventListener("load", function () { settle("loaded"); }, { once: true });
    image.addEventListener("error", function () { settle("failed"); }, { once: true });
  });
}

// A caption is as wide as its figure, and never narrower than 24rem
// (#738). The renderer marks the caption; this finds the figure before it
// - an image in a frame, or the box of a figure arXiv lacks - and watches
// its drawn width, which changes when the image arrives and when the page
// narrows. A custom property, written through the CSSOM, which the
// content policy does not govern; the stylesheet does the rest.
var CAPTION_FLOOR_REM = 24;

function figureBefore(caption) {
  var holder = caption.tagName === "P" ? caption.previousElementSibling : caption.parentElement;
  if (!holder) { return null; }
  return holder.querySelector(".figure-frame img, .figure-absent-box");
}

function fitCaptions(root) {
  if (typeof ResizeObserver === "undefined") { return; }
  root.querySelectorAll(".figure-caption").forEach(function (caption) {
    var figure = figureBefore(caption);
    if (!figure || caption.dataset.captionFitted) { return; }
    caption.dataset.captionFitted = "yes";
    var floor = CAPTION_FLOOR_REM * parseFloat(getComputedStyle(document.documentElement).fontSize);
    new ResizeObserver(function () {
      var width = figure.getBoundingClientRect().width;
      caption.style.setProperty("--figure-caption-width", Math.max(width, floor) + "px");
    }).observe(figure);
  });
}

document.addEventListener("DOMContentLoaded", function () {
  settleFigures(document);
  fitCaptions(document);
});
document.body && document.body.addEventListener("htmx:afterSwap", function (event) {
  settleFigures(event.target);
  fitCaptions(event.target);
});
