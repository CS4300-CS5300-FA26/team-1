// Onboarding and profile settings: "No equipment" can't be combined with other equipment.
// Ticking it clears the others, and ticking anything else clears it. The server enforces the same rule and says so in
// words, so this is only a convenience; without JavaScript the help text and the error message still explain it.
// The widget puts data-exclusive-choice="<value>" on every checkbox in the group.
(function () {
  'use strict';

  document.addEventListener('DOMContentLoaded', function () {
    var boxes = Array.prototype.slice.call(document.querySelectorAll('input[type="checkbox"][data-exclusive-choice]'));

    boxes.forEach(function (box) {
      box.addEventListener('change', function () {
        if (!box.checked) return;
        var exclusiveValue = box.getAttribute('data-exclusive-choice');
        boxes.forEach(function (other) {
          if (other === box || other.name !== box.name) return;
          var otherIsExclusive = other.value === exclusiveValue;
          // Ticking the exclusive choice clears the rest; ticking anything else clears the exclusive one.
          if (box.value === exclusiveValue ? !otherIsExclusive : otherIsExclusive) other.checked = false;
        });
      });
    });
  });
})();
