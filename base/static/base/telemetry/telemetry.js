/*
 * The first-login terms screen. No inline handlers, so it also works under a strict CSP.
 *
 * - opens as a native modal dialog (focus trap, inert page, top layer);
 * - focus goes to the title, not to the switches or the button, so nothing is pre-focused;
 * - Escape does not dismiss it: there is no "later" (the dialog returns on the next page);
 * - once the button is pressed it is disabled, so the acceptance is sent once.
 */
(function () {
  // Confirmation for the destructive buttons on the settings page (no inline handlers).
  document.addEventListener("submit", function (event) {
    var message = event.target && event.target.getAttribute && event.target.getAttribute("data-confirm");
    if (message && !window.confirm(message)) event.preventDefault();
  });

  var dialog = document.getElementById("tl-question");
  if (!dialog) return;

  if (typeof dialog.showModal === "function") {
    if (dialog.open) dialog.close();
    dialog.showModal();
  }
  var title = document.getElementById("tl-question-title");
  if (title) title.focus();

  dialog.addEventListener("cancel", function (event) {
    event.preventDefault();
  });

  dialog.addEventListener("submit", function (event) {
    var buttons = dialog.querySelectorAll("button[type=submit]");
    var pressed = event.submitter;
    if (pressed) pressed.setAttribute("aria-busy", "true");
    // Disable on the next tick: a disabled button is left out of the posted form.
    setTimeout(function () {
      buttons.forEach(function (button) {
        button.disabled = true;
      });
    }, 0);
  });
})();
