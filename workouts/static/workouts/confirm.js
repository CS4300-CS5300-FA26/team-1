// "Are you sure?" for forms marked data-confirm (cancel a workout, delete a workout, template or exercise).
// Opens the page's <dialog data-confirm-dialog>; "Yes" submits the form with confirmed=yes. Without JavaScript (or
// without <dialog> support) the form posts without it and the server shows a confirmation page instead, so the user
// is always asked before anything is discarded.
(function () {
  'use strict';

  document.addEventListener('DOMContentLoaded', function () {
    var dialog = document.querySelector('[data-confirm-dialog]');
    if (!dialog || typeof dialog.showModal !== 'function') return;
    var message = dialog.querySelector('[data-confirm-message]');
    var accept = dialog.querySelector('[data-confirm-accept]');
    var cancel = dialog.querySelector('[data-confirm-cancel]');
    var pendingForm = null;
    var opener = null;

    document.querySelectorAll('form[data-confirm]').forEach(function (form) {
      form.addEventListener('submit', function (event) {
        if (form.querySelector('input[name="confirmed"]')) return; // already confirmed
        event.preventDefault();
        pendingForm = form;
        opener = event.submitter || document.activeElement;
        message.textContent = form.getAttribute('data-confirm');
        accept.textContent = form.getAttribute('data-confirm-label') || 'Yes';
        dialog.showModal();
        cancel.focus(); // the safe choice gets focus first
      });
    });

    accept.addEventListener('click', function () {
      if (!pendingForm) return;
      var confirmed = document.createElement('input');
      confirmed.type = 'hidden';
      confirmed.name = 'confirmed';
      confirmed.value = 'yes';
      pendingForm.appendChild(confirmed);
      dialog.close();
      pendingForm.submit();
    });

    cancel.addEventListener('click', function () {
      dialog.close();
    });

    // Escape also closes it (the dialog's own behaviour); either way focus goes back to the button that opened it.
    dialog.addEventListener('close', function () {
      if (opener && typeof opener.focus === 'function' && document.contains(opener)) opener.focus();
      pendingForm = null;
    });
  });
})();
