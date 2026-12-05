(function () {
  'use strict';

  var result = document.getElementById('result');
  var buttons = document.querySelectorAll('button[data-message]');

  Array.prototype.forEach.call(buttons, function (button) {
    button.addEventListener('click', function () {
      Array.prototype.forEach.call(buttons, function (other) {
        other.setAttribute('aria-pressed', other === button ? 'true' : 'false');
      });
      result.textContent = button.getAttribute('data-message');
    });
  });
})();
