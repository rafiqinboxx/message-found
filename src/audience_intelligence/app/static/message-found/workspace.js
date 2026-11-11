(function () {
  'use strict';

  var live = document.getElementById('live');
  function announce(message) {
    if (!live) return;
    live.textContent = '';
    window.setTimeout(function () { live.textContent = message; }, 50);
  }

  var drawer = document.querySelector('[data-drawer]');
  var drawerScrim = document.querySelector('[data-drawer-scrim]');
  var drawerButton = document.querySelector('[data-open-drawer]');
  function setDrawer(open) {
    if (!drawer || !drawerScrim || !drawerButton) return;
    drawer.hidden = !open;
    drawerScrim.hidden = !open;
    drawerButton.setAttribute('aria-expanded', open ? 'true' : 'false');
    document.body.style.overflow = open ? 'hidden' : '';
    if (open) {
      var close = drawer.querySelector('[data-close-drawer]');
      if (close) close.focus();
    } else {
      drawerButton.focus();
    }
  }
  if (drawerButton) drawerButton.addEventListener('click', function () { setDrawer(true); });
  document.querySelectorAll('[data-close-drawer]').forEach(function (button) {
    button.addEventListener('click', function () { setDrawer(false); });
  });
  if (drawerScrim) drawerScrim.addEventListener('click', function () { setDrawer(false); });

  function legacyCopy(text) {
    var area = document.createElement('textarea');
    var previous = document.activeElement;
    area.value = text;
    area.readOnly = true;
    area.style.cssText = 'position:fixed;left:-9999px;opacity:0';
    document.body.appendChild(area);
    var copied = false;
    try {
      area.focus(); area.select(); area.setSelectionRange(0, text.length);
      copied = document.execCommand('copy');
    } catch (error) { copied = false; }
    document.body.removeChild(area);
    if (previous && previous.focus) previous.focus();
    return copied;
  }
  function copyText(text) {
    if (!text) return Promise.resolve(false);
    if (legacyCopy(text)) return Promise.resolve(true);
    if (navigator.clipboard && navigator.clipboard.writeText && window.isSecureContext) {
      return navigator.clipboard.writeText(text).then(function () { return true; }, function () { return false; });
    }
    return Promise.resolve(false);
  }
  function flashCopy(button, text, successLabel) {
    var original = button.getAttribute('data-copy-label') || button.textContent.trim();
    var width = Math.ceil(button.getBoundingClientRect().width);
    if (width) button.style.width = width + 'px';
    button.style.whiteSpace = 'nowrap';
    copyText(text).then(function (ok) {
      button.textContent = ok ? (successLabel || 'Copied') : 'Copy failed';
      announce(ok ? original + ' copied to the clipboard.' : 'Copy failed. Select the text and copy manually.');
      window.setTimeout(function () {
        button.textContent = original;
        button.style.width = '';
        button.style.whiteSpace = '';
      }, 1800);
    });
  }
  document.querySelectorAll('[data-copy-text]').forEach(function (button) {
    button.addEventListener('click', function () {
      flashCopy(button, button.getAttribute('data-copy-text') || '');
    });
  });
  document.querySelectorAll('[data-copy-target]').forEach(function (button) {
    button.addEventListener('click', function () {
      var target = document.getElementById(button.getAttribute('data-copy-target'));
      flashCopy(button, target ? target.innerText.trim() : '', 'Copied');
    });
  });
  document.querySelectorAll('[data-copy-all]').forEach(function (button) {
    button.addEventListener('click', function () {
      var group = button.getAttribute('data-copy-all');
      var values = Array.prototype.map.call(
        document.querySelectorAll('[data-copy-group="' + group + '"] [data-copy-value]'),
        function (node) { return node.textContent.trim(); }
      ).join('\n\n');
      flashCopy(button, values, 'Copied all');
    });
  });
  document.querySelectorAll('[data-print-brief],[data-brief-pdf]').forEach(function (button) {
    button.addEventListener('click', function () {
      announce('Preparing the brief as a PDF.');
      document.body.classList.add('printing-brief');
      window.setTimeout(function () {
        window.print();
        window.setTimeout(function () {
          document.body.classList.remove('printing-brief');
        }, 400);
      }, 60);
    });
  });

  var creditModal = document.querySelector('[data-credit-modal]');
  var creditScrim = document.querySelector('[data-credit-scrim]');
  var creditTrigger = document.querySelector('[data-add-credits]');
  var creditAmount = document.getElementById('credit-amount');
  var creditTotal = document.querySelector('[data-credit-total]');
  var creditContinue = document.querySelector('[data-credit-continue]');
  function creditValid() {
    var value = Number(creditAmount ? creditAmount.value : NaN);
    var valid = Number.isFinite(value) && value >= 5 && value <= 90;
    if (creditAmount) creditAmount.setAttribute('aria-invalid', valid ? 'false' : 'true');
    if (creditTotal) creditTotal.textContent = valid ? Math.round(value * 10) + ' credits' : '—';
    if (creditContinue) creditContinue.disabled = !valid;
    return valid;
  }
  function setCreditModal(open) {
    if (!creditModal || !creditScrim) return;
    creditModal.hidden = !open;
    creditScrim.hidden = !open;
    document.body.style.overflow = open ? 'hidden' : '';
    if (open) {
      creditValid();
      if (creditAmount) creditAmount.focus();
      announce('Add credits dialog opened.');
    } else if (creditTrigger) creditTrigger.focus();
  }
  if (creditTrigger) creditTrigger.addEventListener('click', function () { setCreditModal(true); });
  document.querySelectorAll('[data-credit-close]').forEach(function (button) {
    button.addEventListener('click', function () { setCreditModal(false); });
  });
  if (creditScrim) creditScrim.addEventListener('click', function () { setCreditModal(false); });
  if (creditAmount) creditAmount.addEventListener('input', creditValid);
  if (creditContinue) creditContinue.addEventListener('click', function () {
    if (!creditValid()) return;
    announce('A payment provider is not connected, so no charge or balance change was made.');
  });

  // Hooks quantity controls preserve the approved compact button structure,
  // while a hidden field carries the selected value through form submission.
  var hookOptions = Array.prototype.slice.call(document.querySelectorAll('[data-hook-count-option]'));
  if (hookOptions.length) {
    var hookEstimate = document.querySelector('[data-hook-estimate]');
    var hookSubmit = document.querySelector('[data-hook-submit]');
    var hookInput = document.querySelector('[data-hook-count-input]');
    function syncHookCount(selected) {
      var count = Number(selected);
      hookOptions.forEach(function (option) {
        var checked = Number(option.getAttribute('data-hook-count-option')) === count;
        option.setAttribute('aria-checked', checked ? 'true' : 'false');
        option.tabIndex = checked ? 0 : -1;
      });
      if (hookInput) hookInput.value = String(count);
      var credits = Math.ceil(count / 5) * 6;
      if (hookEstimate) {
        hookEstimate.innerHTML = count === 5
          ? 'Estimated usage: <strong>6 credits</strong> for 5 hooks'
          : 'Estimated usage: <strong>12 credits</strong> for 10 hooks';
      }
      if (hookSubmit) hookSubmit.textContent = 'Generate ' + count + ' Hooks · ' + credits + ' credits';
    }
    hookOptions.forEach(function (option) {
      option.addEventListener('click', function () {
        syncHookCount(option.getAttribute('data-hook-count-option'));
      });
      option.addEventListener('keydown', function (event) {
        var index = hookOptions.indexOf(option);
        if (event.key === 'ArrowRight' || event.key === 'ArrowDown') {
          event.preventDefault();
          hookOptions[(index + 1) % hookOptions.length].focus();
          syncHookCount(hookOptions[(index + 1) % hookOptions.length].getAttribute('data-hook-count-option'));
        } else if (event.key === 'ArrowLeft' || event.key === 'ArrowUp') {
          event.preventDefault();
          hookOptions[(index + hookOptions.length - 1) % hookOptions.length].focus();
          syncHookCount(hookOptions[(index + hookOptions.length - 1) % hookOptions.length].getAttribute('data-hook-count-option'));
        } else if (event.key === ' ' || event.key === 'Enter') {
          event.preventDefault();
          syncHookCount(option.getAttribute('data-hook-count-option'));
        }
      });
    });
    var initial = hookOptions.find(function (option) { return option.getAttribute('aria-checked') === 'true'; });
    syncHookCount(initial ? initial.getAttribute('data-hook-count-option') : '10');
  }

  var depthCards = Array.prototype.slice.call(document.querySelectorAll('[data-depth-card]'));
  if (depthCards.length) {
    var depthSummary = document.querySelector('[data-depth-summary]');
    var depthDetails = {
      '500': '40 credits · 45 min · Sources: X and YouTube',
      '1000': '40 credits · 20–30 min · Sources: X and YouTube',
      '2000': '74 credits · 40–55 min · Sources: X and YouTube',
      '3000': '108 credits · 60–80 min · Sources: X and YouTube'
    };
    function selectDepth(card, moveFocus) {
      depthCards.forEach(function (item) {
        var selected = item === card;
        var input = item.querySelector('[data-depth-input]');
        if (input) input.checked = selected;
        item.setAttribute('aria-checked', selected ? 'true' : 'false');
        item.tabIndex = selected ? 0 : -1;
      });
      var selectedInput = card.querySelector('[data-depth-input]');
      // Each card carries its own summary so product and demo depths cannot collide on a shared value.
      if (depthSummary && selectedInput) depthSummary.textContent = card.getAttribute('data-depth-detail') || depthDetails[selectedInput.value];
      if (moveFocus) card.focus();
    }
    depthCards.forEach(function (card) {
      var input = card.querySelector('[data-depth-input]');
      card.addEventListener('click', function () { selectDepth(card, false); });
      if (input) input.addEventListener('change', function () { selectDepth(card, false); });
      card.addEventListener('keydown', function (event) {
        var index = depthCards.indexOf(card);
        var next = null;
        if (event.key === 'ArrowRight' || event.key === 'ArrowDown') next = depthCards[(index + 1) % depthCards.length];
        if (event.key === 'ArrowLeft' || event.key === 'ArrowUp') next = depthCards[(index + depthCards.length - 1) % depthCards.length];
        if (event.key === ' ' || event.key === 'Enter') next = card;
        if (!next) return;
        event.preventDefault();
        selectDepth(next, true);
      });
    });
    var checkedDepth = depthCards.find(function (card) {
      var input = card.querySelector('[data-depth-input]');
      return input && input.checked;
    });
    selectDepth(checkedDepth || depthCards[0], false);
  }

  var projectManager = document.querySelector('[data-project-manager]');
  var manageProjects = document.querySelector('[data-manage-projects]');
  if (projectManager && manageProjects) {
    var manageBar = projectManager.querySelector('[data-manage-bar]');
    var projectChecks = Array.prototype.slice.call(projectManager.querySelectorAll('[data-project-check]'));
    var selectedCount = projectManager.querySelector('[data-selected-count]');
    var deleteSelected = projectManager.querySelector('[data-delete-selected]');
    var selectAll = projectManager.querySelector('[data-select-all]');
    var cancelManage = projectManager.querySelector('[data-cancel-manage]');
    projectChecks.forEach(function (check) { check.hidden = true; });
    function syncProjectSelection() {
      var count = projectChecks.filter(function (check) { return check.checked; }).length;
      selectedCount.textContent = count + (count === 1 ? ' project selected' : ' projects selected');
      deleteSelected.disabled = count === 0;
      selectAll.textContent = count === projectChecks.length ? 'Clear all' : 'Select all';
    }
    function setManaging(active) {
      projectManager.classList.toggle('managing', active);
      manageBar.hidden = !active;
      manageProjects.hidden = active;
      projectChecks.forEach(function (check) {
        check.hidden = !active;
        if (!active) check.checked = false;
      });
      syncProjectSelection();
      if (active && projectChecks[0]) projectChecks[0].focus();
      if (!active) manageProjects.focus();
    }
    manageProjects.addEventListener('click', function () { setManaging(true); });
    cancelManage.addEventListener('click', function () { setManaging(false); });
    projectChecks.forEach(function (check) { check.addEventListener('change', syncProjectSelection); });
    selectAll.addEventListener('click', function () {
      var allSelected = projectChecks.every(function (check) { return check.checked; });
      projectChecks.forEach(function (check) { check.checked = !allSelected; });
      syncProjectSelection();
    });
    projectManager.querySelectorAll('.proj-card').forEach(function (link) {
      link.addEventListener('click', function (event) {
        if (!projectManager.classList.contains('managing')) return;
        event.preventDefault();
        var check = link.closest('[data-project-row]').querySelector('[data-project-check]');
        check.checked = !check.checked;
        syncProjectSelection();
      });
    });
    projectManager.addEventListener('submit', function (event) {
      var count = projectChecks.filter(function (check) { return check.checked; }).length;
      if (!count || !window.confirm('Delete ' + count + (count === 1 ? ' selected project?' : ' selected projects?'))) {
        event.preventDefault();
        return;
      }
      deleteSelected.disabled = true;
    });
  }

  document.querySelectorAll('[data-cancel-research]').forEach(function (form) {
    form.addEventListener('submit', function (event) {
      if (!window.confirm('Cancel this research? Your confirmed progress will remain saved.')) event.preventDefault();
    });
  });

  document.querySelectorAll('[data-downstream-generate]').forEach(function (form) {
    form.addEventListener('submit', function () {
      var button = form.querySelector('button[type="submit"],button:not([type])');
      if (button) button.disabled = true;
    });
  });

  var downstreamState = document.querySelector('[data-generation-state="generating"]');
  if (downstreamState) {
    var downstreamStarted = Date.now();
    var downstreamCard = downstreamState.hasAttribute('data-generation-card');
    var downstreamMisses = 0;
    // Card state: the copy never changes on a timer. Only a lost status check replaces it,
    // with an action; the generation itself is never resubmitted from here.
    function downstreamUnreachable() {
      downstreamMisses += 1;
      if (!downstreamCard || downstreamMisses < 8) return;
      window.clearInterval(downstreamPoll);
      downstreamState.querySelector('.gen-dots').hidden = true;
      downstreamState.querySelector('[data-generation-heading]').textContent = 'We couldn’t check on your ' + (downstreamState.getAttribute('data-generation-label') || 'output');
      downstreamState.querySelector('[data-generation-support]').textContent = 'It may still be running. Refresh this page to see the latest result; your inputs are saved.';
      downstreamState.querySelector('[data-generation-action]').hidden = false;
    }
    var downstreamPoll = window.setInterval(function () {
      if (!downstreamCard && Date.now() - downstreamStarted > 60000) {
        downstreamState.querySelector('[role="status"]').textContent = 'Still generating — this is taking a little longer than usual.';
      }
      window.fetch(downstreamState.getAttribute('data-generation-endpoint'), {credentials: 'same-origin'})
        .then(function (response) { return response.ok ? response.json() : null; })
        .then(function (value) {
          if (!value) { downstreamUnreachable(); return; }
          downstreamMisses = 0;
          if (value.status !== 'GENERATING') {
            window.clearInterval(downstreamPoll);
            window.location.reload();
          }
        }).catch(downstreamUnreachable);
    }, 2000);
  }

  var gapForm = document.querySelector('[data-gap-form]');
  if (gapForm) {
    var gapMessages = gapForm.querySelector('[data-gap-messages]');
    var gapAdd = gapForm.querySelector('[data-gap-add]');
    var gapEstimate = gapForm.querySelector('[data-gap-estimate]');
    var gapSubmit = gapForm.querySelector('[data-gap-submit]');
    function gapCards() {
      return Array.prototype.slice.call(gapMessages.querySelectorAll('[data-gap-card]'));
    }
    function syncGapForm() {
      var cards = gapCards();
      cards.forEach(function (card, index) {
        var number = index + 1;
        var message = card.querySelector('[data-gap-message]');
        var where = card.querySelector('[data-gap-where]');
        var messageLabel = card.querySelector('[data-gap-message-label]');
        var whereLabel = card.querySelector('[data-gap-where-label]');
        var count = card.querySelector('[data-gap-count]');
        var remove = card.querySelector('[data-gap-remove]');
        card.querySelector('[data-gap-number]').textContent = 'Brand message ' + number;
        message.id = 'g-msg-' + number;
        where.id = 'g-where-' + number;
        messageLabel.htmlFor = message.id;
        whereLabel.htmlFor = where.id;
        var limit = parseInt(message.getAttribute('data-gap-max') || '250', 10);
        var over = message.value.length > limit;
        count.textContent = message.value.length + ' / ' + limit;
        count.style.color = over ? 'var(--err)' : '';
        if (over) message.setAttribute('aria-invalid', 'true'); else message.removeAttribute('aria-invalid');
        remove.hidden = cards.length === 1;
      });
      var credits = cards.length * 8;
      var noun = cards.length === 1 ? 'message' : 'messages';
      gapEstimate.innerHTML = 'Estimated usage: <strong>' + credits + ' credits</strong> for ' + cards.length + ' ' + noun;
      gapSubmit.textContent = 'Generate Messaging Gap · ' + credits + ' credits';
      gapAdd.disabled = cards.length >= 5;
    }
    gapMessages.addEventListener('input', function (event) {
      if (event.target.matches('[data-gap-message]')) syncGapForm();
    });
    gapMessages.addEventListener('click', function (event) {
      var remove = event.target.closest('[data-gap-remove]');
      if (!remove || gapCards().length === 1) return;
      remove.closest('[data-gap-card]').remove();
      syncGapForm();
    });
    gapAdd.addEventListener('click', function () {
      if (gapCards().length >= 5) return;
      var template = gapCards()[0].cloneNode(true);
      template.querySelector('[data-gap-message]').value = '';
      template.querySelector('[data-gap-where]').value = '';
      gapMessages.appendChild(template);
      syncGapForm();
      template.querySelector('[data-gap-message]').focus();
    });
    syncGapForm();
    // Oversized text is never cut: the founder is told which message to shorten and nothing is sent.
    gapForm.addEventListener('submit', function (event) {
      var problem = '';
      gapCards().forEach(function (card, index) {
        var message = card.querySelector('[data-gap-message]');
        var limit = parseInt(message.getAttribute('data-gap-max') || '250', 10);
        if (!problem && message.value.length > limit) {
          problem = 'Brand message ' + (index + 1) + ' is ' + message.value.length + ' characters. Shorten it to ' + limit + ' characters or fewer.';
        }
      });
      var box = gapForm.querySelector('[data-gap-length-error]');
      if (box) { box.textContent = problem; box.hidden = !problem; }
      if (problem) {
        event.preventDefault();
        if (gapSubmit) gapSubmit.disabled = false;
      }
    });
  }

  var usageChart = document.querySelector('[data-usage-chart]');
  if (usageChart) {
    var usageSeries = JSON.parse(usageChart.getAttribute('data-usage-series'));
    var usageBars = usageChart.querySelector('[data-usage-bars]');
    var usageOptions = Array.prototype.slice.call(usageChart.querySelectorAll('[data-usage-range]'));
    function renderUsage(range) {
      var series = usageSeries[range];
      var peak = Math.max.apply(null, series.map(function (item) { return item.v; }).concat([1]));
      usageBars.innerHTML = '';
      series.forEach(function (item) {
        var column = document.createElement('div');
        column.className = 'usage-bar-column';
        var value = document.createElement('span');
        value.className = 'usage-bar-value'; value.textContent = String(item.v);
        var bar = document.createElement('div');
        bar.className = 'usage-bar';
        bar.style.height = Math.max(3, Math.round(item.v / peak * 100)) + '%';
        if (item.v === peak) bar.classList.add('peak');
        bar.setAttribute('role', 'img');
        bar.setAttribute('aria-label', item.l + ': ' + item.v + ' credits');
        var label = document.createElement('span');
        label.className = 'usage-bar-label'; label.textContent = item.l;
        column.appendChild(value); column.appendChild(bar); column.appendChild(label);
        usageBars.appendChild(column);
      });
      usageOptions.forEach(function (button) {
        button.setAttribute('aria-pressed', button.getAttribute('data-usage-range') === range ? 'true' : 'false');
      });
      window.sessionStorage.setItem('message-found-usage-range', range);
    }
    usageOptions.forEach(function (button) {
      button.addEventListener('click', function () { renderUsage(button.getAttribute('data-usage-range')); });
    });
    var savedRange = window.sessionStorage.getItem('message-found-usage-range');
    renderUsage(usageSeries[savedRange] ? savedRange : 'weekly');
  }

  var progressShell = document.querySelector('[data-progress-endpoint]');
  if (progressShell && progressShell.getAttribute('data-progress-active') === 'true') {
    var progressEndpoint = progressShell.getAttribute('data-progress-endpoint');
    var analyzedNode = document.querySelector('[data-progress-analyzed]');
    var headerAnalyzed = document.querySelector('[data-progress-header-analyzed]');
    var depthNode = document.querySelector('[data-progress-depth]');
    var progressBar = document.querySelector('[data-progress-bar]');
    var etaNode = document.querySelector('[data-progress-eta]');
    var nowNode = document.querySelector('[data-progress-stage-label]');
    var statusPanel = document.querySelector('[data-progress-status]');
    var statusMessage = document.querySelector('[data-progress-message]');
    var warmupDots = document.querySelector('[data-progress-dots]');
    var displayed = Number((analyzedNode ? analyzedNode.textContent : '0').replace(/,/g, '')) || 0;
    var confirmed = displayed;
    var animation = null;
    var reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    function paintCount(value, depth) {
      displayed = Math.min(depth, Math.max(displayed, Math.round(value)));
      var formatted = displayed.toLocaleString();
      if (analyzedNode) analyzedNode.textContent = formatted;
      if (headerAnalyzed) headerAnalyzed.textContent = formatted;
      if (progressBar) progressBar.style.width = Math.min(100, displayed / depth * 100) + '%';
    }
    function animateTo(target, depth) {
      target = Math.min(depth, Math.max(confirmed, Number(target) || 0));
      confirmed = target;
      if (animation) window.cancelAnimationFrame(animation);
      if (reducedMotion || target <= displayed) { paintCount(target, depth); return; }
      var startValue = displayed;
      var started = performance.now();
      function frame(now) {
        var ratio = Math.min(1, (now - started) / 520);
        paintCount(startValue + (target - startValue) * (1 - Math.pow(1 - ratio, 3)), depth);
        if (ratio < 1) animation = window.requestAnimationFrame(frame);
      }
      animation = window.requestAnimationFrame(frame);
    }
    var sessionEnded = false;
    function setConnectionLost() {
      if (!statusPanel || !statusMessage) return;
      statusPanel.className = 'progress-status status-slowdown';
      statusPanel.removeAttribute('data-target-reached');
      statusMessage.textContent = 'Connection lost. Research may still be running. We’ll reconnect automatically.';
    }
    // An expired session returns 401. Polling can never recover from that, so
    // the chain stops and the message says what actually happened instead of
    // promising a reconnection that cannot occur.
    function setSessionEnded() {
      sessionEnded = true;
      if (!statusPanel || !statusMessage) return;
      statusPanel.className = 'progress-status status-slowdown';
      statusPanel.removeAttribute('data-target-reached');
      statusMessage.textContent = '';
      statusMessage.appendChild(document.createTextNode(
        'Your session ended. Your research is still running. '));
      var link = document.createElement('a');
      link.href = '/login';
      link.textContent = 'Sign in again to see current progress.';
      statusMessage.appendChild(link);
    }
    function applyProgress(payload) {
      var depth = Math.max(1, Number(payload.depth) || 1);
      // Before the first confirmed admission the bar stays an inert track: nothing
      // measurable exists yet, so it must not fill and then jump. The stages carry
      // progress; the illustration in the status box carries liveness.
      var settled = Boolean(payload.settled);
      if (progressBar) {
        progressBar.parentNode.classList.toggle('planning', !settled);
        if (!settled) progressBar.style.width = '0%';
      }
      if (!settled) {
        var count = Number(payload.analyzed || 0).toLocaleString();
        if (analyzedNode) analyzedNode.textContent = count;
        if (headerAnalyzed) headerAnalyzed.textContent = count;
        if (depthNode) depthNode.textContent = depth.toLocaleString();
        if (etaNode) etaNode.textContent = '';
        paintStatus(payload);
        paintStages(payload);
        return;
      }
      animateTo(payload.analyzed, depth);
      if (depthNode) depthNode.textContent = depth.toLocaleString();
      if (etaNode) {
        if (payload.eta_seconds === null) etaNode.textContent = '';
        else {
          var etaMinutes = Math.max(1, Math.round(Number(payload.eta_seconds) / 60));
          etaNode.textContent = 'Estimated ' + etaMinutes +
            (etaMinutes === 1 ? ' minute' : ' minutes') + ' remaining';
        }
      }
      paintStatus(payload);
      paintStages(payload);
    }
    function paintStatus(payload) {
      if (nowNode) nowNode.textContent = payload.now_message || payload.stage_label;
      if (!statusPanel || !statusMessage) return;
      statusPanel.className = 'progress-status status-' + (payload.state_kind || 'running');
      if (payload.operational) statusPanel.setAttribute('data-operational', '');
      else statusPanel.removeAttribute('data-operational');
      // The warm-up line is sized as a banner; the approved copy that replaces it
      // is not. The marker has to move with the copy or the two disagree.
      var warming = !payload.settled && !payload.operational;
      if (warming) statusPanel.setAttribute('data-warmup', '');
      else statusPanel.removeAttribute('data-warmup');
      // The server decides when the dots show: warm-up for demonstrations; the whole active run for live research.
      // They are dropped while an operational message owns the box and on any terminal state.
      var showDots = payload.dots === undefined ? (!payload.settled && !payload.operational) : Boolean(payload.dots);
      // The dots continue the sentence, so one closing full stop is dropped while they run (the warm-up line has
      // none). Punctuation between sentences is untouched.
      var line = payload.status_message || '';
      if (showDots && /[^.]\.$/.test(line)) line = line.slice(0, -1);
      statusMessage.textContent = line;
      if (showDots) {
        if (!warmupDots) {
          warmupDots = document.createElement('span');
          warmupDots.className = 'dots';
          warmupDots.setAttribute('data-progress-dots', '');
          warmupDots.setAttribute('aria-hidden', 'true');
          warmupDots.innerHTML = '<i>.</i><i>.</i><i>.</i>';
        }
        warmupDots.classList.remove('dots-gap');
        statusMessage.appendChild(warmupDots);
      }
      // Screened target reached while synthesis or the support check continues: the same notice, darker.
      if (payload.target_reached) statusPanel.setAttribute('data-target-reached', '');
      else statusPanel.removeAttribute('data-target-reached');
    }
    // Stages only ever move forward. The server already reports a high-water mark,
    // but a poll that arrives out of order must not walk a completed stage back.
    var shownStage = 0;
    var visited = {};
    function paintStages(payload) {
      var current = Math.max(shownStage, Number(payload.stage) || 1);
      shownStage = current;
      (payload.reached || []).forEach(function (stage) { visited[Number(stage)] = true; });
      document.querySelectorAll('[data-progress-stage]').forEach(function (node) {
        var stage = Number(node.getAttribute('data-progress-stage'));
        // A stage the run skipped stays plain: a tick would claim work that never
        // happened. Stage 5 is legitimately absent when no top-up round ran.
        var done = stage < current && visited[stage] === true;
        node.classList.toggle('done', done);
        node.classList.toggle('now', stage === current);
        var marker = node.querySelector('.stage-n');
        if (marker) marker.textContent = done ? '✓' : String(stage);
      });
    }
    function pollProgress() {
      fetch(progressEndpoint, { cache: 'no-store', headers: { 'Accept': 'application/json' } })
        .then(function (response) {
          if (response.status === 401) {
            var expired = new Error('session expired');
            expired.sessionExpired = true;
            throw expired;
          }
          if (!response.ok) throw new Error('progress request failed');
          return response.json();
        })
        .then(function (payload) {
          // A terminal cancellation must be rendered from the authoritative
          // server view as one atomic state. Painting the terminal word onto the
          // still-running layout first produced a brief, contradictory screen.
          if (payload.terminal && payload.state_kind === 'cancelled') {
            window.location.reload();
            return;
          }
          applyProgress(payload);
          if (payload.terminal) {
            window.setTimeout(function () { window.location.reload(); }, reducedMotion ? 0 : 560);
            return;
          }
          window.setTimeout(pollProgress, 600);
        })
        .catch(function (error) {
          if (error && error.sessionExpired) {
            setSessionEnded();
            return;
          }
          setConnectionLost();
          window.setTimeout(pollProgress, 1200);
        });
    }
    window.addEventListener('offline', setConnectionLost);
    window.addEventListener('online', function () {
      if (!sessionEnded) pollProgress();
    });
    pollProgress();
  }

  // Exact audience language stays clamped to the approved two-line presentation.
  // The full stored excerpt is always in the DOM, so it remains available to
  // assistive technology and to find-in-page; only its height is constrained.
  function syncClamp(node) {
    var text = node.previousElementSibling;
    if (!text || !text.hasAttribute('data-clamp')) return;
    var expanded = text.hasAttribute('data-expanded');
    if (!expanded && text.scrollHeight - text.clientHeight <= 1) {
      node.hidden = true;
      return;
    }
    node.hidden = false;
    node.textContent = expanded ? 'Show less' : 'Read more';
    node.setAttribute('aria-expanded', expanded ? 'true' : 'false');
  }

  var clampToggles = Array.prototype.slice.call(
    document.querySelectorAll('[data-clamp-toggle]')
  );
  if (clampToggles.length) {
    clampToggles.forEach(function (toggle) {
      syncClamp(toggle);
      toggle.addEventListener('click', function () {
        var text = toggle.previousElementSibling;
        if (!text) return;
        if (text.hasAttribute('data-expanded')) text.removeAttribute('data-expanded');
        else text.setAttribute('data-expanded', '');
        syncClamp(toggle);
      });
    });
    // Findings cards open on demand, so re-measure when a card is revealed.
    document.querySelectorAll('.finding').forEach(function (card) {
      card.addEventListener('toggle', function () {
        card.querySelectorAll('[data-clamp-toggle]').forEach(syncClamp);
      });
    });
    window.addEventListener('resize', function () {
      clampToggles.forEach(syncClamp);
    });
  }

  document.addEventListener('keydown', function (event) {
    if (event.key !== 'Escape') return;
    if (creditModal && !creditModal.hidden) { setCreditModal(false); return; }
    if (drawer && !drawer.hidden) setDrawer(false);
  });
})();
