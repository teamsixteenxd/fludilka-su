/* Флудилка.su — запись голосовых через MediaRecorder + Web Audio API. */
(function () {
  'use strict';

  var EFFECT_NAMES = {
    original: 'оригинал',
    nightcore: 'nightcore / high pitch',
    slowed: 'slowed + reverb',
    lofi: 'перегруз / lo-fi 2007'
  };

  var hasSupport = !!(navigator.mediaDevices &&
    navigator.mediaDevices.getUserMedia &&
    window.MediaRecorder);

  function formatTime(seconds) {
    var m = Math.floor(seconds / 60);
    var s = Math.floor(seconds % 60);
    return m + ':' + (s < 10 ? '0' : '') + s;
  }

  function makeImpulse(ctx, seconds, decay) {
    var rate = ctx.sampleRate;
    var length = Math.floor(rate * seconds);
    var impulse = ctx.createBuffer(2, length, rate);
    for (var channel = 0; channel < 2; channel += 1) {
      var data = impulse.getChannelData(channel);
      for (var i = 0; i < length; i += 1) {
        data[i] = (Math.random() * 2 - 1) * Math.pow(1 - i / length, decay);
      }
    }
    return impulse;
  }

  function makeDistortionCurve(amount) {
    var samples = 4096;
    var curve = new Float32Array(samples);
    var k = amount;
    for (var i = 0; i < samples; i += 1) {
      var x = (i * 2) / samples - 1;
      var distorted = ((1 + k) * x) / (1 + k * Math.abs(x));
      /* лёгкий биткраш для вайба старого микрофона */
      curve[i] = Math.round(distorted * 24) / 24;
    }
    return curve;
  }

  function processBuffer(buffer, effect) {
    var rate = 1;
    if (effect === 'nightcore') rate = 1.28;
    else if (effect === 'slowed') rate = 0.82;

    var tail = effect === 'slowed' ? 1.8 : 0.12;
    var sampleRate = 44100;
    var seconds = buffer.duration / rate + tail;
    var length = Math.max(1, Math.ceil(seconds * sampleRate));
    var OfflineCtor = window.OfflineAudioContext || window.webkitOfflineAudioContext;
    var ctx = new OfflineCtor(1, length, sampleRate);

    var source = ctx.createBufferSource();
    source.buffer = buffer;
    source.playbackRate.value = rate;

    var node = source;

    if (effect === 'nightcore') {
      var shelf = ctx.createBiquadFilter();
      shelf.type = 'highshelf';
      shelf.frequency.value = 3200;
      shelf.gain.value = 5;
      node.connect(shelf);
      node = shelf;

      var comp = ctx.createDynamicsCompressor();
      comp.threshold.value = -18;
      comp.ratio.value = 4;
      node.connect(comp);
      node = comp;
    } else if (effect === 'slowed') {
      var convolver = ctx.createConvolver();
      convolver.buffer = makeImpulse(ctx, 1.7, 2.2);

      var dry = ctx.createGain();
      dry.gain.value = 0.72;
      var wet = ctx.createGain();
      wet.gain.value = 0.55;

      var mix = ctx.createGain();
      node.connect(dry);
      node.connect(convolver);
      convolver.connect(wet);
      dry.connect(mix);
      wet.connect(mix);
      node = mix;

      var lowpass = ctx.createBiquadFilter();
      lowpass.type = 'lowpass';
      lowpass.frequency.value = 6500;
      node.connect(lowpass);
      node = lowpass;
    } else if (effect === 'lofi') {
      var shaper = ctx.createWaveShaper();
      shaper.curve = makeDistortionCurve(90);
      shaper.oversample = '2x';

      var highpass = ctx.createBiquadFilter();
      highpass.type = 'highpass';
      highpass.frequency.value = 360;

      var lp = ctx.createBiquadFilter();
      lp.type = 'lowpass';
      lp.frequency.value = 2600;

      var gain = ctx.createGain();
      gain.gain.value = 0.85;

      node.connect(shaper);
      shaper.connect(highpass);
      highpass.connect(lp);
      lp.connect(gain);
      node = gain;
    }

    node.connect(ctx.destination);
    source.start(0);
    return ctx.startRendering();
  }

  function audioBufferToWav(buffer) {
    var numChannels = Math.min(2, buffer.numberOfChannels);
    var sampleRate = buffer.sampleRate;
    var numFrames = buffer.length;
    var bytesPerSample = 2;
    var blockAlign = numChannels * bytesPerSample;
    var dataSize = numFrames * blockAlign;
    var bufferSize = 44 + dataSize;
    var arrayBuffer = new ArrayBuffer(bufferSize);
    var view = new DataView(arrayBuffer);
    var offset = 0;

    function writeString(value) {
      for (var i = 0; i < value.length; i += 1) {
        view.setUint8(offset, value.charCodeAt(i));
        offset += 1;
      }
    }
    function writeUint32(value) {
      view.setUint32(offset, value, true);
      offset += 4;
    }
    function writeUint16(value) {
      view.setUint16(offset, value, true);
      offset += 2;
    }

    writeString('RIFF');
    writeUint32(36 + dataSize);
    writeString('WAVE');
    writeString('fmt ');
    writeUint32(16);
    writeUint16(1);
    writeUint16(numChannels);
    writeUint32(sampleRate);
    writeUint32(sampleRate * blockAlign);
    writeUint16(blockAlign);
    writeUint16(16);
    writeString('data');
    writeUint32(dataSize);

    var channels = [];
    for (var ch = 0; ch < numChannels; ch += 1) {
      channels.push(buffer.getChannelData(ch));
    }
    for (var frame = 0; frame < numFrames; frame += 1) {
      for (var c = 0; c < numChannels; c += 1) {
        var sample = Math.max(-1, Math.min(1, channels[c][frame]));
        view.setInt16(offset, sample < 0 ? sample * 0x8000 : sample * 0x7FFF, true);
        offset += 2;
      }
    }
    return arrayBuffer;
  }

  function initRecorder(box) {
    var form = box.closest('form');
    if (!form) return;
    var input = form.querySelector('[data-voice-input]');
    var recordBtn = box.querySelector('[data-record]');
    var stopBtn = box.querySelector('[data-stop]');
    var attachBtn = box.querySelector('[data-attach]');
    var effectSelect = box.querySelector('[data-effect]');
    var timerEl = box.querySelector('[data-timer]');
    var statusEl = box.querySelector('[data-voice-status]');
    var preview = box.querySelector('[data-preview]');

    if (!recordBtn || !input) return;

    if (!hasSupport) {
      recordBtn.disabled = true;
      if (statusEl) {
        statusEl.textContent = 'Этот браузер не умеет записывать с микрофона. Попробуй Chrome или Firefox.';
      }
      return;
    }

    var mediaRecorder = null;
    var chunks = [];
    var stream = null;
    var timerId = null;
    var startedAt = 0;
    var rawBuffer = null;
    var previewUrl = null;
    var recording = false;

    function setStatus(text) {
      if (statusEl) statusEl.textContent = text;
    }

    function updateTimer() {
      var seconds = Math.floor((Date.now() - startedAt) / 1000);
      if (timerEl) timerEl.textContent = formatTime(seconds);
      if (seconds >= 60) stopRecording();
    }

    async function startRecording() {
      if (recording) return;
      chunks = [];
      rawBuffer = null;
      input.value = '';
      if (previewUrl) {
        URL.revokeObjectURL(previewUrl);
        previewUrl = null;
      }
      if (preview) {
        preview.hidden = true;
        preview.removeAttribute('src');
      }
      if (attachBtn) attachBtn.disabled = true;

      try {
        stream = await navigator.mediaDevices.getUserMedia({
          audio: {
            echoCancellation: false,
            noiseSuppression: false,
            autoGainControl: false
          }
        });
      } catch (error) {
        setStatus('Доступ к микрофону запрещён. Разреши его в настройках браузера.');
        return;
      }

      var mimeType = '';
      var candidates = [
        'audio/webm;codecs=opus',
        'audio/webm',
        'audio/ogg;codecs=opus',
        'audio/mp4'
      ];
      for (var i = 0; i < candidates.length; i += 1) {
        if (window.MediaRecorder.isTypeSupported && window.MediaRecorder.isTypeSupported(candidates[i])) {
          mimeType = candidates[i];
          break;
        }
      }

      try {
        mediaRecorder = mimeType
          ? new MediaRecorder(stream, { mimeType: mimeType })
          : new MediaRecorder(stream);
      } catch (error) {
        setStatus('Не удалось запустить запись: ' + error.message);
        if (stream) stream.getTracks().forEach(function (track) { track.stop(); });
        stream = null;
        return;
      }

      mediaRecorder.addEventListener('dataavailable', function (event) {
        if (event.data && event.data.size > 0) chunks.push(event.data);
      });
      mediaRecorder.addEventListener('stop', onStopped);

      mediaRecorder.start();
      recording = true;
      startedAt = Date.now();
      recordBtn.disabled = true;
      if (stopBtn) stopBtn.disabled = false;
      setStatus('Идёт запись... Говори. Максимум 60 секунд.');
      timerId = window.setInterval(updateTimer, 200);
      updateTimer();
    }

    function stopRecording() {
      if (!recording) return;
      recording = false;
      if (timerId) {
        window.clearInterval(timerId);
        timerId = null;
      }
      recordBtn.disabled = false;
      if (stopBtn) stopBtn.disabled = true;
      if (mediaRecorder && mediaRecorder.state !== 'inactive') {
        mediaRecorder.stop();
      }
      if (stream) {
        stream.getTracks().forEach(function (track) { track.stop(); });
        stream = null;
      }
      setStatus('Обрабатываю запись...');
    }

    async function onStopped() {
      var blob = new Blob(chunks, { type: (chunks[0] && chunks[0].type) || 'audio/webm' });
      chunks = [];
      if (!blob.size) {
        setStatus('Запись пустая. Проверь микрофон и попробуй снова.');
        return;
      }
      try {
        var arrayBuffer = await blob.arrayBuffer();
        var AudioCtx = window.AudioContext || window.webkitAudioContext;
        var decodeCtx = new AudioCtx();
        rawBuffer = await decodeCtx.decodeAudioData(arrayBuffer);
        await decodeCtx.close();
        if (attachBtn) attachBtn.disabled = false;
        setStatus('Запись готова. Выбери эффект и нажми «Прикрепить».');
      } catch (error) {
        setStatus('Не удалось декодировать запись: ' + error.message);
      }
    }

    async function attachVoice() {
      if (!rawBuffer) return;
      if (attachBtn) attachBtn.disabled = true;
      var effect = effectSelect ? effectSelect.value : 'original';
      setStatus('Накладываю эффект «' + (EFFECT_NAMES[effect] || effect) + '»...');
      try {
        var rendered = await processBuffer(rawBuffer, effect);
        var wav = audioBufferToWav(rendered);
        var wavBlob = new Blob([wav], { type: 'audio/wav' });

        if (previewUrl) URL.revokeObjectURL(previewUrl);
        previewUrl = URL.createObjectURL(wavBlob);
        if (preview) {
          preview.src = previewUrl;
          preview.hidden = false;
        }

        var data = new FormData();
        data.append('file', wavBlob, 'voice.wav');
        var response = await fetch('/api/voice', {
          method: 'POST',
          body: data,
          credentials: 'same-origin'
        });
        var result = await response.json();
        if (!response.ok || !result.ok || !result.url) {
          throw new Error((result && result.error) || 'сервер отказал');
        }
        input.value = result.url;
        setStatus('Голосовое прикреплено (' + (EFFECT_NAMES[effect] || effect) + '). Теперь отправь запись.');
      } catch (error) {
        setStatus('Ошибка обработки: ' + error.message);
        if (attachBtn) attachBtn.disabled = false;
      }
    }

    recordBtn.addEventListener('click', startRecording);
    if (stopBtn) stopBtn.addEventListener('click', stopRecording);
    if (attachBtn) attachBtn.addEventListener('click', attachVoice);

    form.addEventListener('submit', function () {
      if (recording) stopRecording();
    });
  }

  document.querySelectorAll('[data-voice-form]').forEach(initRecorder);

  document.querySelectorAll('[data-voice-toggle]').forEach(function (button) {
    button.addEventListener('click', function () {
      var target = document.getElementById(button.dataset.voiceToggle);
      if (!target) return;
      target.hidden = !target.hidden;
      if (!target.hidden && target.scrollIntoView) {
        target.scrollIntoView({ block: 'nearest' });
      }
    });
  });
})();
