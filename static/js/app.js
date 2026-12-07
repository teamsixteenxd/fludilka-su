/* Флудилка.su — общий клиентский скрипт: темы, плеер, статус, цитаты, Konami. */
(function () {
  'use strict';

  var root = document.documentElement;
  var FLUDILKA = window.FLUDILKA || { user: null };

  /* ----------------------------- тема ---------------------------------- */

  var themeBtn = document.getElementById('theme-toggle');
  var THEMES = ['classic', 'night', 'pink', 'green'];

  function updateThemeLabel(theme) {
    if (!themeBtn) return;
    var label = themeBtn.querySelector('.theme-toggle-label');
    if (label) label.textContent = 'Сменить тему · ' + theme;
  }

  if (themeBtn) {
    updateThemeLabel(root.getAttribute('data-theme') || 'classic');
    themeBtn.addEventListener('click', function () {
      var current = root.getAttribute('data-theme') || 'classic';
      var index = THEMES.indexOf(current);
      var next = THEMES[(index + 1) % THEMES.length];
      root.setAttribute('data-theme', next);
      try { localStorage.setItem('fludilka_theme', next); } catch (e) {}
      updateThemeLabel(next);
      fetch('/api/theme', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ theme: next }),
        credentials: 'same-origin'
      }).catch(function () {});
    });
  }

  /* ----------------------------- плеер --------------------------------- */

  var audio = document.getElementById('global-audio');
  var player = {
    tracks: [],
    index: -1,
    currentUrl: '',
    currentTitle: '',
    seeking: false,
    lastSave: 0
  };

  var els = {
    title: document.getElementById('player-title'),
    cur: document.getElementById('player-cur'),
    dur: document.getElementById('player-dur'),
    seek: document.getElementById('player-seek'),
    volume: document.getElementById('player-volume'),
    play: document.getElementById('player-play'),
    prev: document.getElementById('player-prev'),
    next: document.getElementById('player-next'),
    listBtn: document.getElementById('player-toggle-list'),
    playlist: document.getElementById('playlist-box'),
    items: document.getElementById('playlist-items'),
    count: document.getElementById('playlist-count')
  };

  function formatTime(seconds) {
    if (!isFinite(seconds) || seconds < 0) seconds = 0;
    var m = Math.floor(seconds / 60);
    var s = Math.floor(seconds % 60);
    return m + ':' + (s < 10 ? '0' : '') + s;
  }

  function updatePlayButton() {
    if (!els.play) return;
    els.play.textContent = audio && !audio.paused ? 'II' : '▶';
    els.play.title = audio && !audio.paused ? 'Пауза' : 'Играть';
  }

  function updateActivePlaylist() {
    if (!els.items) return;
    var items = els.items.querySelectorAll('.playlist-item');
    for (var i = 0; i < items.length; i++) {
      items[i].classList.toggle('active', Number(items[i].dataset.index) === player.index);
    }
  }

  function savePlayerState() {
    try {
      sessionStorage.setItem('fludilka_player', JSON.stringify({
        url: player.currentUrl,
        title: player.currentTitle,
        time: audio ? audio.currentTime : 0,
        playing: audio ? !audio.paused : false,
        volume: audio ? audio.volume : 0.7
      }));
    } catch (e) {}
  }

  function setSource(url, title, autoplay) {
    if (!audio) return;
    player.currentUrl = url;
    player.currentTitle = title;
    audio.src = url;
    audio.load();
    if (els.title) els.title.textContent = title;
    if (els.cur) els.cur.textContent = '0:00';
    if (els.dur) els.dur.textContent = '0:00';
    if (els.seek) els.seek.value = 0;
    updateActivePlaylist();
    if (autoplay) {
      var promise = audio.play();
      if (promise && promise.catch) {
        promise.catch(function () {
          if (els.title) els.title.textContent = title + ' — нажми ▶';
        });
      }
    }
    updatePlayButton();
  }

  function findTrackIndex(url) {
    for (var i = 0; i < player.tracks.length; i++) {
      if (player.tracks[i].url === url) return i;
    }
    return -1;
  }

  function playTrackAt(index) {
    if (index < 0 || index >= player.tracks.length) return;
    player.index = index;
    var track = player.tracks[index];
    setSource(track.url, track.artist + ' — ' + track.title, true);
  }

  function playExternal(url, title) {
    var found = findTrackIndex(url);
    player.index = found;
    setSource(url, title || 'Аудиозапись', true);
    updateActivePlaylist();
  }

  function stepTrack(delta) {
    if (!player.tracks.length) {
      if (els.title) els.title.textContent = 'Плейлист пуст. Загрузи трек в «Аудиозаписях».';
      return;
    }
    var index = player.index;
    if (index < 0) index = findTrackIndex(player.currentUrl);
    if (index < 0) index = 0;
    else {
      index = index + delta;
      if (index < 0) index = player.tracks.length - 1;
      if (index >= player.tracks.length) index = 0;
    }
    playTrackAt(index);
  }

  function renderPlaylist() {
    if (!els.items) return;
    els.items.innerHTML = '';
    if (els.count) {
      els.count.textContent = player.tracks.length ? '(' + player.tracks.length + ')' : '';
    }
    if (!player.tracks.length) {
      var empty = document.createElement('div');
      empty.className = 'playlist-empty';
      empty.textContent = 'Треков пока нет. Загрузи первый в «Аудиозаписях».';
      els.items.appendChild(empty);
      return;
    }
    player.tracks.forEach(function (track, index) {
      var button = document.createElement('button');
      button.type = 'button';
      button.className = 'playlist-item';
      button.dataset.index = String(index);
      var artist = document.createElement('span');
      artist.className = 'pl-artist';
      artist.textContent = track.artist + ' — ';
      var title = document.createElement('span');
      title.textContent = track.title;
      button.appendChild(artist);
      button.appendChild(title);
      button.addEventListener('click', function () {
        playTrackAt(index);
      });
      els.items.appendChild(button);
    });
    updateActivePlaylist();
  }

  function loadTracks() {
    fetch('/api/audio/tracks', { credentials: 'same-origin' })
      .then(function (response) { return response.json(); })
      .then(function (data) {
        player.tracks = Array.isArray(data.tracks) ? data.tracks : [];
        renderPlaylist();
        restorePlayerState();
      })
      .catch(function () {
        if (els.title) els.title.textContent = 'Не удалось загрузить плейлист.';
      });
  }

  function restorePlayerState() {
    var state = null;
    try { state = JSON.parse(sessionStorage.getItem('fludilka_player') || 'null'); } catch (e) {}
    if (!state || !state.url) return;
    var index = findTrackIndex(state.url);
    player.index = index;
    setSource(state.url, state.title || 'Продолжаем слушать', false);
    if (typeof state.volume === 'number') {
      audio.volume = state.volume;
      if (els.volume) els.volume.value = String(Math.round(state.volume * 100));
    }
    var resumeTime = state.time || 0;
    var resumePlaying = !!state.playing;
    var onReady = function () {
      if (resumeTime > 0 && isFinite(audio.duration)) {
        audio.currentTime = Math.min(resumeTime, Math.max(0, audio.duration - 0.3));
      }
      if (resumePlaying) {
        audio.play().catch(function () {
          if (els.title) els.title.textContent = player.currentTitle + ' — нажми ▶';
        });
      }
    };
    if (audio.readyState >= 1) onReady();
    else audio.addEventListener('loadedmetadata', onReady, { once: true });
  }

  if (audio) {
    var savedVolume = null;
    try { savedVolume = localStorage.getItem('fludilka_volume'); } catch (e) {}
    if (savedVolume !== null) {
      var volumeValue = Math.max(0, Math.min(1, Number(savedVolume)));
      audio.volume = volumeValue;
      if (els.volume) els.volume.value = String(Math.round(volumeValue * 100));
    } else {
      audio.volume = 0.7;
    }

    audio.addEventListener('loadedmetadata', function () {
      if (els.dur) els.dur.textContent = formatTime(audio.duration);
    });
    audio.addEventListener('timeupdate', function () {
      if (els.cur) els.cur.textContent = formatTime(audio.currentTime);
      if (!player.seeking && els.seek && isFinite(audio.duration) && audio.duration > 0) {
        els.seek.value = String(Math.round((audio.currentTime / audio.duration) * 1000));
      }
      var now = Date.now();
      if (now - player.lastSave > 2500) {
        player.lastSave = now;
        savePlayerState();
      }
    });
    audio.addEventListener('play', updatePlayButton);
    audio.addEventListener('pause', function () {
      updatePlayButton();
      savePlayerState();
    });
    audio.addEventListener('ended', function () {
      stepTrack(1);
    });
    audio.addEventListener('error', function () {
      if (els.title && player.currentUrl) {
        els.title.textContent = 'Ошибка воспроизведения. Может, файл побился при перекачке.';
      }
    });
    window.addEventListener('beforeunload', savePlayerState);

    if (els.play) {
      els.play.addEventListener('click', function () {
        if (!audio.src) {
          if (player.tracks.length) playTrackAt(0);
          else if (els.title) els.title.textContent = 'Плейлист пуст. Загрузи трек в «Аудиозаписях».';
          return;
        }
        if (audio.paused) {
          audio.play().catch(function () {});
        } else {
          audio.pause();
        }
      });
    }
    if (els.prev) els.prev.addEventListener('click', function () { stepTrack(-1); });
    if (els.next) els.next.addEventListener('click', function () { stepTrack(1); });

    if (els.seek) {
      els.seek.addEventListener('input', function () {
        player.seeking = true;
        if (isFinite(audio.duration) && audio.duration > 0) {
          audio.currentTime = (Number(els.seek.value) / 1000) * audio.duration;
        }
      });
      els.seek.addEventListener('change', function () {
        player.seeking = false;
        savePlayerState();
      });
    }

    if (els.volume) {
      els.volume.addEventListener('input', function () {
        var value = Math.max(0, Math.min(1, Number(els.volume.value) / 100));
        audio.volume = value;
        try { localStorage.setItem('fludilka_volume', String(value)); } catch (e) {}
      });
    }

    if (els.listBtn && els.playlist) {
      els.listBtn.addEventListener('click', function () {
        els.playlist.hidden = !els.playlist.hidden;
      });
      document.addEventListener('click', function (event) {
        if (els.playlist.hidden) return;
        if (els.playlist.contains(event.target) || els.listBtn.contains(event.target)) return;
        els.playlist.hidden = true;
      });
    }

    document.addEventListener('click', function (event) {
      var button = event.target.closest('[data-play-src]');
      if (!button) return;
      event.preventDefault();
      playExternal(button.dataset.playSrc, button.dataset.playTitle || 'Аудиозапись');
    });

    updatePlayButton();
    loadTracks();
  }

  /* ------------------------- быстрый статус ---------------------------- */

  document.querySelectorAll('[data-status-edit]').forEach(function (span) {
    span.addEventListener('click', function () {
      if (span.dataset.editing === '1') return;
      span.dataset.editing = '1';
      var oldValue = span.dataset.status || '';
      var input = document.createElement('input');
      input.type = 'text';
      input.maxLength = 140;
      input.value = oldValue;
      input.className = 'status-input';
      input.setAttribute('aria-label', 'Статус профиля');
      span.textContent = '';
      span.appendChild(input);
      input.focus();
      input.select();

      var finished = false;
      function renderStatus(text) {
        span.textContent = text;
        span.dataset.editing = '0';
      }
      function finish(save) {
        if (finished) return;
        finished = true;
        var value = input.value.trim().slice(0, 140);
        if (!save) {
          renderStatus(oldValue || 'Нажми, чтобы написать статус...');
          return;
        }
        span.dataset.status = value;
        renderStatus(value || 'Нажми, чтобы написать статус...');
        fetch('/api/status', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ status: value }),
          credentials: 'same-origin'
        }).then(function (response) { return response.json(); }).catch(function () {
          renderStatus(oldValue || 'Нажми, чтобы написать статус...');
        });
      }
      input.addEventListener('keydown', function (event) {
        if (event.key === 'Enter') {
          event.preventDefault();
          finish(true);
        } else if (event.key === 'Escape') {
          event.preventDefault();
          finish(false);
        }
      });
      input.addEventListener('blur', function () { finish(true); });
    });
  });

  /* ------------------------- цитирование ------------------------------- */

  function insertQuote(postId) {
    var textarea = document.getElementById('reply-text');
    if (!textarea) return false;
    var snippet = '>>' + postId + '\n';
    var start = typeof textarea.selectionStart === 'number' ? textarea.selectionStart : textarea.value.length;
    var end = typeof textarea.selectionEnd === 'number' ? textarea.selectionEnd : textarea.value.length;
    textarea.value = textarea.value.slice(0, start) + snippet + textarea.value.slice(end);
    textarea.focus();
    textarea.selectionStart = textarea.selectionEnd = start + snippet.length;
    if (textarea.scrollIntoView) textarea.scrollIntoView({ block: 'center' });
    return true;
  }

  document.querySelectorAll('.quote-btn').forEach(function (button) {
    button.addEventListener('click', function () {
      insertQuote(button.dataset.postId);
    });
  });

  document.addEventListener('click', function (event) {
    var link = event.target.closest('.post-ref');
    if (!link) return;
    var id = link.dataset.postRef;
    if (!id) return;
    var inserted = insertQuote(id);
    if (inserted) {
      event.preventDefault();
      try { history.replaceState(null, '', '#post-' + id); } catch (e) {}
    }
  });

  /* ------------------------- подтверждения ----------------------------- */

  document.querySelectorAll('form[data-confirm]').forEach(function (form) {
    form.addEventListener('submit', function (event) {
      if (!window.confirm(form.dataset.confirm || 'Точно?')) {
        event.preventDefault();
      }
    });
  });

  /* ------------------------- автоскрытие флешей ------------------------ */

  document.querySelectorAll('[data-flash]').forEach(function (flash) {
    window.setTimeout(function () {
      if (flash.parentNode) flash.parentNode.removeChild(flash);
    }, 8000);
  });

  /* ------------------------- фото и лайки ------------------------------- */

  document.querySelectorAll('[data-photo-input]').forEach(function (input) {
    input.addEventListener('change', function () {
      var form = input.closest('form');
      if (!form) return;
      var name = form.querySelector('[data-photo-name]');
      var preview = form.querySelector('[data-photo-preview]');
      var file = input.files && input.files[0];
      if (name) {
        name.textContent = file ? file.name + ' — сожмётся в WebP' : 'Фото до 12 МБ — сожмётся в WebP';
      }
      if (!preview) return;
      if (preview.dataset.url) {
        URL.revokeObjectURL(preview.dataset.url);
        delete preview.dataset.url;
      }
      if (file) {
        var url = URL.createObjectURL(file);
        preview.src = url;
        preview.dataset.url = url;
        preview.hidden = false;
      } else {
        preview.hidden = true;
        preview.removeAttribute('src');
      }
    });
  });

  document.addEventListener('click', function (event) {
    var button = event.target.closest('[data-like-post]');
    if (!button) return;
    event.preventDefault();
    if (!FLUDILKA.user) {
      window.location.href = '/login';
      return;
    }
    if (button.dataset.busy === '1') return;
    button.dataset.busy = '1';
    fetch('/api/wall/' + button.dataset.likePost + '/like', {
      method: 'POST',
      credentials: 'same-origin'
    })
      .then(function (response) { return response.json(); })
      .then(function (data) {
        if (!data || !data.ok) return;
        button.classList.toggle('liked', !!data.liked);
        var count = button.querySelector('[data-like-count]');
        if (count) count.textContent = String(data.likes);
      })
      .catch(function () {})
      .then(function () { button.dataset.busy = '0'; });
  });

  /* ------------------------- BB-коды и смайлы --------------------------- */

  function insertAtCursor(textarea, text, closeTag) {
    if (!textarea) return;
    var start = typeof textarea.selectionStart === 'number' ? textarea.selectionStart : textarea.value.length;
    var end = typeof textarea.selectionEnd === 'number' ? textarea.selectionEnd : textarea.value.length;
    var selected = textarea.value.slice(start, end);
    var insertion = closeTag ? text + selected + closeTag : text;
    textarea.value = textarea.value.slice(0, start) + insertion + textarea.value.slice(end);
    var caret = start + insertion.length;
    if (closeTag && selected) caret = start + text.length + selected.length;
    textarea.focus();
    textarea.selectionStart = textarea.selectionEnd = caret;
  }

  document.querySelectorAll('[data-bb-toolbar]').forEach(function (toolbar) {
    var form = toolbar.closest('form');
    var textarea = form ? form.querySelector('textarea') : null;
    toolbar.addEventListener('click', function (event) {
      var button = event.target.closest('[data-bb], [data-bb-smiley]');
      if (!button) return;
      event.preventDefault();
      if (button.dataset.bbSmiley) {
        insertAtCursor(textarea, button.dataset.bbSmiley, '');
      } else {
        insertAtCursor(textarea, button.dataset.bb || '', button.dataset.bbClose || '');
      }
    });
  });

  /* ------------------------- жалобы ------------------------------------ */

  document.addEventListener('click', function (event) {
    var button = event.target.closest('[data-report-type]');
    if (!button) return;
    event.preventDefault();
    if (!FLUDILKA.user) {
      window.location.href = '/login';
      return;
    }
    var reason = window.prompt('Что не так с этим сообщением? Опиши коротко:');
    if (!reason) return;
    var form = document.createElement('form');
    form.method = 'post';
    form.action = '/report';
    [
      ['target_type', button.dataset.reportType],
      ['target_id', button.dataset.reportId],
      ['reason', reason]
    ].forEach(function (pair) {
      var input = document.createElement('input');
      input.type = 'hidden';
      input.name = pair[0];
      input.value = pair[1];
      form.appendChild(input);
    });
    document.body.appendChild(form);
    form.submit();
  });

  /* ------------------------- лайтбокс ---------------------------------- */

  var lightbox = document.createElement('div');
  lightbox.className = 'lightbox';
  lightbox.hidden = true;
  lightbox.innerHTML = '<button type="button" class="lightbox-close" aria-label="Закрыть">×</button><img alt="">';
  document.body.appendChild(lightbox);
  var lightboxImg = lightbox.querySelector('img');
  var lightboxClose = lightbox.querySelector('.lightbox-close');

  function closeLightbox() {
    lightbox.hidden = true;
    lightboxImg.removeAttribute('src');
  }

  document.addEventListener('click', function (event) {
    var link = event.target.closest('[data-lightbox]');
    if (!link) return;
    event.preventDefault();
    lightboxImg.src = link.dataset.lightbox || link.getAttribute('href');
    lightbox.hidden = false;
  });
  lightboxClose.addEventListener('click', closeLightbox);
  lightbox.addEventListener('click', function (event) {
    if (event.target === lightbox) closeLightbox();
  });

  /* ------------------------- Konami-код -------------------------------- */

  var KONAMI = ['ArrowUp', 'ArrowUp', 'ArrowDown', 'ArrowDown', 'ArrowLeft', 'ArrowRight', 'ArrowLeft', 'ArrowRight', 'b', 'a'];
  var konamiPos = 0;
  var konamiBusy = false;
  var secretTimer = null;

  function hideSecret() {
    var overlay = document.getElementById('secret-overlay');
    if (overlay) {
      overlay.hidden = true;
      overlay.classList.remove('show');
    }
  }

  function showSecret(message, url) {
    var overlay = document.getElementById('secret-overlay');
    var text = document.getElementById('secret-text');
    var link = document.getElementById('secret-link');
    if (!overlay || !text) return;
    text.textContent = message;
    if (link) {
      if (url) {
        link.href = url;
        link.hidden = false;
      } else {
        link.hidden = true;
      }
    }
    overlay.hidden = false;
    overlay.classList.remove('show');
    void overlay.offsetWidth;
    overlay.classList.add('show');
    if (secretTimer) window.clearTimeout(secretTimer);
    secretTimer = window.setTimeout(hideSecret, 20000);
  }

  function unlockBunkerNav(url) {
    var nav = document.querySelector('.nav');
    if (!nav || nav.querySelector('.nav-secret')) return;
    var link = document.createElement('a');
    link.href = url || '/forum/s/bunker';
    link.className = 'nav-secret';
    link.textContent = '☠ Бункер админа';
    nav.appendChild(link);
  }

  function triggerKonami() {
    if (konamiBusy) return;
    if (!FLUDILKA.user) {
      showSecret('Код верный! Но награду получают только зарегистрированные. Войди и попробуй снова.', '/login');
      return;
    }
    konamiBusy = true;
    fetch('/api/konami', { method: 'POST', credentials: 'same-origin' })
      .then(function (response) { return response.json(); })
      .then(function (data) {
        if (data && data.ok) {
          showSecret(data.message, data.url);
          if (data.url) unlockBunkerNav(data.url);
        } else {
          showSecret('Код не сработал. Попробуй ещё раз, медленно.', null);
        }
      })
      .catch(function () {
        showSecret('Сервер не ответил. Может, админ спит после 2007-го.', null);
      })
      .then(function () { konamiBusy = false; });
  }

  document.addEventListener('keydown', function (event) {
    if (event.repeat) return;
    var key = event.key;
    if (key.length === 1) key = key.toLowerCase();
    if (key === KONAMI[konamiPos]) {
      konamiPos += 1;
      if (konamiPos === KONAMI.length) {
        konamiPos = 0;
        triggerKonami();
      }
    } else {
      konamiPos = key === KONAMI[0] ? 1 : 0;
    }
  });

  var secretClose = document.getElementById('secret-close');
  if (secretClose) secretClose.addEventListener('click', hideSecret);
  document.addEventListener('keydown', function (event) {
    if (event.key === 'Escape') {
      hideSecret();
      closeLightbox();
    }
  });

  /* ------------------------- клавиатурные сокращения ------------------- */

  var KEYS = {
    r: 'reply',      // ответить в тему / написать на стене
    f: 'search',     // поиск
    l: 'like',       // лайк текущего поста
    q: 'quote',      // цитировать (в фокусе textarea)
  };

  document.addEventListener('keydown', function (event) {
    if (event.repeat) return;
    if (event.target && (event.target.tagName === 'INPUT' || event.target.tagName === 'TEXTAREA' || event.target.isContentEditable)) return;
    var key = event.key.toLowerCase();
    var action = KEYS[key];
    if (!action) return;

    event.preventDefault();

    if (action === 'reply') {
      var textarea = document.getElementById('reply-text') || document.querySelector('textarea[name="text"]');
      if (textarea) {
        textarea.focus();
        textarea.scrollIntoView({ block: 'center' });
      }
    } else if (action === 'search') {
      var searchInput = document.querySelector('input[name="q"]');
      if (searchInput) {
        searchInput.focus();
        searchInput.scrollIntoView({ block: 'center' });
      } else {
        var link = document.querySelector('a[href="/search"]');
        if (link) window.location.href = link.href;
      }
    } else if (action === 'like') {
      var likeBtn = document.querySelector('[data-like-post]');
      if (likeBtn && FLUDILKA.user) {
        likeBtn.click();
      }
    } else if (action === 'quote') {
      var quoteBtn = document.querySelector('.quote-btn');
      if (quoteBtn && FLUDILKA.user) {
        quoteBtn.click();
      }
    }
  });
})();
