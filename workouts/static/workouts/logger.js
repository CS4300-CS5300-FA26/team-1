// Workout logger (workouts/templates/workouts/session.html): saves each set as you change it, and runs the optional
// rest timer after a set is ticked done.
//
// Without JavaScript every set row still works: each has a "Save" button that posts its form, and the server
// redirects back. With it, changes post in the background (Accept: application/json) and the page never reloads.
//
// Rest timer: counts down from the exercise's rest time, then beeps (Web Audio, no sound file) and vibrates where
// supported. It keeps its end time in sessionStorage, so it carries on across the page reloads that adding a set or an
// exercise causes. The countdown isn't announced every second; a polite live region says when rest starts and ends.
(function () {
  'use strict';

  var TIMER_KEY = 'fitpro-rest-timer';
  var SETTINGS = { 'rest-timer': 'fitpro-rest-timer-on', 'rest-sound': 'fitpro-rest-sound-on' };

  function storageGet(store, key) {
    try { return store.getItem(key); } catch (e) { return null; }
  }

  function storageSet(store, key, value) {
    try {
      if (value === null) store.removeItem(key);
      else store.setItem(key, value);
    } catch (e) { /* storage blocked: settings last for this page only */ }
  }

  function setting(name) {
    var input = document.querySelector('[data-setting="' + name + '"]');
    return input ? input.checked : true;
  }

  // --- Saving sets ---------------------------------------------------------------------------

  function rowFor(form) {
    var box = document.querySelector('input[form="' + form.id + '"][data-set-done]');
    return box ? box.closest('[data-set-row]') : null;
  }

  // Add or remove one id in a field's aria-describedby, keeping any others it has.
  function describedBy(field, id, on) {
    var ids = (field.getAttribute('aria-describedby') || '').split(/\s+/).filter(function (value) {
      return value && value !== id;
    });
    if (on) ids.push(id);
    if (ids.length) field.setAttribute('aria-describedby', ids.join(' '));
    else field.removeAttribute('aria-describedby');
  }

  // The exercise's error line, linked to the invalid field so it's read with that field (PR #72 review).
  function showError(entry, text, field) {
    var error = entry.querySelector('[data-set-error]');
    if (!error) return;
    error.textContent = text || '';
    error.hidden = !text;
    entry.querySelectorAll('[aria-describedby~="' + error.id + '"]').forEach(function (linked) {
      describedBy(linked, error.id, false);
    });
    if (field) {
      field.setAttribute('aria-invalid', 'true');
      describedBy(field, error.id, true);
      field.focus();
    }
  }

  function countDone() {
    var counter = document.querySelector('[data-sets-done]');
    if (counter) counter.textContent = String(document.querySelectorAll('[data-set-done]:checked').length);
  }

  // Saves still on their way to the server. Finish (and any other form on the page) waits for them, so a set ticked
  // just before tapping Finish is saved first instead of being dropped as not done (PR #72 review).
  var pendingSaves = new Set();

  function track(promise) {
    pendingSaves.add(promise);
    promise.then(function () { pendingSaves.delete(promise); });
    return promise;
  }

  // Sets whose latest save failed, by form id. Finish asks before leaving those changes behind (PR #72 review).
  var failedSaves = {};

  function noteSaveResult(form, ok) {
    if (ok) delete failedSaves[form.id];
    else failedSaves[form.id] = true;
    if (!Object.keys(failedSaves).length) {
      var warning = document.querySelector('[data-save-warning]');
      if (warning) { warning.textContent = ''; warning.hidden = true; }
    }
  }

  // Saves of the same set go one after another. Typing a weight and then ticking the set sends two saves; if they ran
  // side by side the server could apply the older one (not done) last.
  var lastSaveFor = {};

  function save(form, onDone) {
    var previous = lastSaveFor[form.id] || Promise.resolve();
    var next = track(previous.then(function () { return send(form, onDone); }));
    lastSaveFor[form.id] = next;
    return next;
  }

  function send(form, onDone) {
    var entry = form.closest('[data-entry]');
    var row = rowFor(form);
    if (row) row.setAttribute('aria-busy', 'true');
    // FormData is read when the save is sent, so a queued save carries the set as it is by then.
    return (fetch(form.action, {
      method: 'POST',
      body: new FormData(form),
      headers: { Accept: 'application/json' },
      credentials: 'same-origin'
    })
      .then(function (response) {
        return response.json().then(function (data) { return { ok: response.ok, data: data }; });
      })
      .then(function (result) {
        if (row) row.removeAttribute('aria-busy');
        document.querySelectorAll('[form="' + form.id + '"][aria-invalid]').forEach(function (field) {
          field.removeAttribute('aria-invalid');
        });
        if (!result.ok) {
          var errors = result.data.errors || {};
          var name = Object.keys(errors)[0];
          var field = name ? document.querySelector('[form="' + form.id + '"][name$="-' + name + '"]') : null;
          var number = row ? row.querySelector('th').textContent.trim() : '';
          showError(entry, 'Set ' + number + ': ' + (name ? errors[name][0] : 'Could not save.'), field);
          noteSaveResult(form, false);
          if (onDone) onDone(false, result.data);
          return;
        }
        showError(entry, '');
        noteSaveResult(form, true);
        if (onDone) onDone(true, result.data);
      })
      .catch(function () {
        if (row) row.removeAttribute('aria-busy');
        showError(entry, 'Could not save. Check your connection and try again.');
        noteSaveResult(form, false);
        if (onDone) onDone(false, {});
      }));
  }

  // Hold Finish, Add set, Add exercise and the other plain forms until every pending set save has settled, then send
  // them as the user asked. Forms that ask first (data-confirm: cancel, delete, remove) are left to confirm.js.
  //
  // Finish also stops once if a set didn't save: finishing drops sets that aren't done, so the change would be lost.
  // The warning says which; tapping Finish again (with the same sets still failing) is the user saying "finish anyway".
  function holdSubmitsWhileSaving() {
    document.querySelectorAll('[data-logger] form:not([data-set-form]):not([data-rest-form]):not([data-confirm])')
      .forEach(function (form) {
        form.addEventListener('submit', function (event) {
          if (!pendingSaves.size) {
            if (form.hasAttribute('data-finish')) warnAboutFailedSaves(form, event);
            return;
          }
          event.preventDefault();
          var submitter = event.submitter;
          if (submitter) submitter.setAttribute('aria-disabled', 'true');
          Promise.all(Array.from(pendingSaves)).then(function () {
            if (submitter) submitter.removeAttribute('aria-disabled');
            // requestSubmit runs this handler again; with nothing pending it lets the submission through.
            if (form.requestSubmit) form.requestSubmit(submitter || undefined);
            else form.submit();
          });
        });
      });
  }

  function warnAboutFailedSaves(form, event) {
    var failed = Object.keys(failedSaves).sort();
    var warning = document.querySelector('[data-save-warning]');
    if (!failed.length || !warning || form.getAttribute('data-acknowledged') === failed.join()) return;
    event.preventDefault();
    form.setAttribute('data-acknowledged', failed.join());
    var count = failed.length === 1 ? '1 set' : failed.length + ' sets';
    warning.textContent = count + ' didn’t save (see the messages above). Fix and try again, or tap Finish workout ' +
      'again to finish without ' + (failed.length === 1 ? 'that change.' : 'those changes.');
    warning.hidden = false;
  }

  function setUpSets() {
    document.querySelectorAll('form[data-set-form]').forEach(function (form) {
      var inputs = document.querySelectorAll('[form="' + form.id + '"]');
      inputs.forEach(function (input) {
        if (input.matches('[data-set-done]')) {
          input.addEventListener('change', function () {
            Sound.unlock(); // a tap is the moment browsers allow sound to be set up
            var row = rowFor(form);
            var before = !input.checked;
            save(form, function (ok, data) {
              if (!ok) {
                // Show what the server still has: a failed untick leaves the set done (PR #72 review).
                input.checked = before;
              } else if (row) {
                row.classList.toggle('set-row--done', !!data.completed);
              }
              countDone();
              if (ok && data.completed) Timer.startFor(form.closest('[data-entry]'), data.rest_seconds);
            });
          });
        } else {
          input.addEventListener('change', function () { save(form); });
        }
      });
    });

    // Rest time per exercise saves as soon as it changes.
    document.querySelectorAll('form[data-rest-form]').forEach(function (form) {
      var select = form.querySelector('select');
      select.addEventListener('change', function () {
        var entry = form.closest('[data-entry]');
        fetch(form.action, {
          method: 'POST',
          body: new FormData(form),
          headers: { Accept: 'application/json' },
          credentials: 'same-origin'
        }).then(function (response) {
          if (response.ok) entry.setAttribute('data-rest-seconds', select.value);
          else showError(entry, 'Could not change the rest time.');
        });
      });
    });
  }

  // --- Sound -------------------------------------------------------------------------------

  var Sound = {
    context: null,
    unlock: function () {
      var Context = window.AudioContext || window.webkitAudioContext;
      if (!Context) return;
      if (!this.context) this.context = new Context();
      if (this.context.state === 'suspended') this.context.resume();
      var hint = document.querySelector('[data-rest-sound-hint]');
      if (hint) hint.hidden = true;
    },

    // A reload (adding a set or an exercise) starts a new page with no sound allowed yet, while a rest timer carries
    // on. Browsers allow it again after the user's next tap or key press, so take the first one (PR #72 review).
    unlockOnNextGesture: function () {
      var self = this;
      var events = ['click', 'keydown', 'touchend'];
      function unlock() {
        events.forEach(function (name) { document.removeEventListener(name, unlock, true); });
        self.unlock();
      }
      events.forEach(function (name) { document.addEventListener(name, unlock, true); });
    },
    beep: function () {
      if (!this.context) return;
      var ctx = this.context;
      [0, 0.3, 0.6].forEach(function (offset, index) {
        var oscillator = ctx.createOscillator();
        var gain = ctx.createGain();
        var start = ctx.currentTime + offset;
        oscillator.type = 'sine';
        oscillator.frequency.value = index === 2 ? 1320 : 880;
        gain.gain.setValueAtTime(0.0001, start);
        gain.gain.exponentialRampToValueAtTime(0.4, start + 0.02);
        gain.gain.exponentialRampToValueAtTime(0.0001, start + 0.22);
        oscillator.connect(gain).connect(ctx.destination);
        oscillator.start(start);
        oscillator.stop(start + 0.25);
      });
    }
  };

  // --- Rest timer ----------------------------------------------------------------------------

  function spoken(seconds) {
    var minutes = Math.floor(seconds / 60);
    var rest = seconds % 60;
    var parts = [];
    if (minutes) parts.push(minutes + (minutes === 1 ? ' minute' : ' minutes'));
    if (rest) parts.push(rest + (rest === 1 ? ' second' : ' seconds'));
    return parts.join(' ') || '0 seconds';
  }

  function clock(seconds) {
    var minutes = Math.floor(seconds / 60);
    var rest = seconds % 60;
    return minutes + ':' + (rest < 10 ? '0' : '') + rest;
  }

  var Timer = {
    panel: null,
    endAt: 0,
    total: 0,
    interval: null,
    hideTimeout: null,

    init: function () {
      this.panel = document.querySelector('[data-rest-timer]');
      if (!this.panel) return;
      this.time = this.panel.querySelector('[data-rest-time]');
      this.label = this.panel.querySelector('.rest-timer__label');
      this.ring = this.panel.querySelector('[data-rest-ring]');
      this.announcer = document.querySelector('[data-rest-announce]');
      var self = this;
      this.panel.querySelectorAll('[data-rest-adjust]').forEach(function (button) {
        button.addEventListener('click', function () {
          self.adjust(parseInt(button.getAttribute('data-rest-adjust'), 10));
        });
      });
      this.panel.querySelector('[data-rest-skip]').addEventListener('click', function () {
        self.stop('Rest skipped.');
      });
      // Pick up a rest that was running before the page reloaded.
      var saved = JSON.parse(storageGet(sessionStorage, TIMER_KEY) || 'null');
      if (saved && saved.path === location.pathname && saved.endAt > Date.now()) {
        this.run(saved.endAt, saved.total, saved.name, false);
        var hint = this.panel.querySelector('[data-rest-sound-hint]');
        if (hint && setting('rest-sound') && !Sound.context) hint.hidden = false;
      } else {
        storageSet(sessionStorage, TIMER_KEY, null);
      }
    },

    startFor: function (entry, seconds) {
      if (!this.panel || !setting('rest-timer') || !seconds) return;
      var name = entry ? entry.getAttribute('data-exercise-name') : '';
      this.run(Date.now() + seconds * 1000, seconds, name, true);
    },

    run: function (endAt, total, name, announce) {
      clearInterval(this.interval);
      clearTimeout(this.hideTimeout);
      this.endAt = endAt;
      this.total = total;
      this.name = name || '';
      this.label.textContent = this.name ? 'Rest · ' + this.name : 'Rest';
      this.panel.classList.remove('rest-timer--done');
      this.panel.hidden = false;
      this.save();
      if (announce) this.say('Rest started: ' + spoken(total) + '.');
      var self = this;
      this.tick();
      this.interval = setInterval(function () { self.tick(); }, 250);
    },

    remaining: function () {
      return Math.max(0, Math.ceil((this.endAt - Date.now()) / 1000));
    },

    tick: function () {
      var left = this.remaining();
      this.time.textContent = clock(left);
      if (this.ring) this.ring.style.strokeDashoffset = String(100 - (left / Math.max(1, this.total)) * 100);
      if (left <= 0) this.finish();
    },

    adjust: function (delta) {
      var left = Math.max(0, this.remaining() + delta);
      this.endAt = Date.now() + left * 1000;
      this.total = Math.max(this.total, left);
      this.save();
      this.tick();
    },

    finish: function () {
      clearInterval(this.interval);
      storageSet(sessionStorage, TIMER_KEY, null);
      this.panel.classList.add('rest-timer--done');
      this.time.textContent = 'Go!';
      if (setting('rest-sound')) Sound.beep();
      if (navigator.vibrate) navigator.vibrate([200, 100, 200]);
      this.say('Rest over. Time for your next set.');
      var self = this;
      this.hideTimeout = setTimeout(function () { self.panel.hidden = true; }, 5000);
    },

    stop: function (message) {
      clearInterval(this.interval);
      clearTimeout(this.hideTimeout);
      storageSet(sessionStorage, TIMER_KEY, null);
      this.panel.hidden = true;
      if (message) this.say(message);
    },

    save: function () {
      storageSet(sessionStorage, TIMER_KEY, JSON.stringify({
        endAt: this.endAt, total: this.total, name: this.name, path: location.pathname
      }));
    },

    say: function (text) {
      if (!this.announcer) return;
      this.announcer.textContent = '';
      var announcer = this.announcer;
      // A short delay so screen readers notice the change even when the text repeats.
      setTimeout(function () { announcer.textContent = text; }, 50);
    }
  };

  // --- Timer settings --------------------------------------------------------------------------

  function setUpSettings() {
    var group = document.querySelector('[data-timer-settings]');
    if (!group) return;
    group.hidden = false;
    group.querySelectorAll('[data-setting]').forEach(function (input) {
      var key = SETTINGS[input.getAttribute('data-setting')];
      var saved = storageGet(localStorage, key);
      if (saved !== null) input.checked = saved === 'on';
      input.addEventListener('change', function () {
        storageSet(localStorage, key, input.checked ? 'on' : 'off');
        if (input.getAttribute('data-setting') === 'rest-timer' && !input.checked) Timer.stop('Rest timer off.');
        if (input.getAttribute('data-setting') === 'rest-sound' && input.checked) Sound.unlock();
      });
    });
  }

  document.addEventListener('DOMContentLoaded', function () {
    if (!document.querySelector('[data-logger]')) return;
    setUpSets();
    holdSubmitsWhileSaving();
    setUpSettings();
    Sound.unlockOnNextGesture();
    if (document.querySelector('[data-logger][data-live]')) Timer.init();
  });
})();
