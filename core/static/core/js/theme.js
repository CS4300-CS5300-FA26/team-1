// Light/dark theme toggle and the small-screen menu for the header (see core/static/core/css/theme.css).
// With no saved choice the page follows the operating system. Clicking the theme button saves an
// explicit "light" or "dark" in localStorage; base.html applies it before first paint.
// Everything here is an enhancement: without JavaScript the theme follows the OS and the menu wraps.
(function () {
  'use strict';

  var STORAGE_KEY = 'fitpro-theme';
  var root = document.documentElement;
  var prefersDark = window.matchMedia('(prefers-color-scheme: dark)');

  function currentTheme() {
    return root.dataset.theme || (prefersDark.matches ? 'dark' : 'light');
  }

  function renderThemeButton(button) {
    var dark = currentTheme() === 'dark';
    // A toggle button keeps one label ("Dark mode"); aria-pressed says whether it is on.
    button.setAttribute('aria-pressed', String(dark));
    button.querySelector('[data-theme-icon]').textContent = dark ? '☾' : '☀';
  }

  function setUpThemeToggle() {
    var button = document.querySelector('[data-theme-toggle]');
    if (!button) return;

    button.hidden = false;
    renderThemeButton(button);

    button.addEventListener('click', function () {
      var next = currentTheme() === 'dark' ? 'light' : 'dark';
      root.dataset.theme = next;
      try {
        localStorage.setItem(STORAGE_KEY, next);
      } catch (e) {
        // Storage can be blocked (private mode); the choice then lasts for this page only.
      }
      renderThemeButton(button);
    });

    // Follow OS changes while the user hasn't picked a theme.
    prefersDark.addEventListener('change', function () {
      if (!root.dataset.theme) renderThemeButton(button);
    });
  }

  // Small screens: the nav collapses behind a "Menu" button (a disclosure, so aria-expanded says its state).
  function setUpMenu() {
    var header = document.querySelector('[data-site-header]');
    var button = header && header.querySelector('[data-nav-toggle]');
    if (!button) return;

    header.setAttribute('data-nav-collapsible', '');
    button.hidden = false;

    function setOpen(open) {
      button.setAttribute('aria-expanded', String(open));
      if (open) header.setAttribute('data-nav-open', '');
      else header.removeAttribute('data-nav-open');
    }

    button.addEventListener('click', function () {
      setOpen(button.getAttribute('aria-expanded') !== 'true');
    });

    // Escape closes the open menu and puts focus back on its button.
    header.addEventListener('keydown', function (event) {
      if (event.key === 'Escape' && button.getAttribute('aria-expanded') === 'true') {
        setOpen(false);
        button.focus();
      }
    });
  }

  document.addEventListener('DOMContentLoaded', function () {
    setUpThemeToggle();
    setUpMenu();
  });
})();
