/* Apply the saved appearance before first paint (no flash). */
(function () {
  var t = localStorage.getItem("theme");
  if (t === "light" || t === "dark") document.documentElement.dataset.theme = t;
})();
