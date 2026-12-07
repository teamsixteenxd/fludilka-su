/* Флудилка.su — граффити на HTML5 Canvas 400×200. */
(function () {
  'use strict';

  var COLORS = [
    '#000000', '#ffffff', '#c0392b', '#e67e22',
    '#f1c40f', '#27ae60', '#16a085', '#2980b9',
    '#8e44ad', '#d35400', '#7f8c8d', '#ff69b4'
  ];

  function initPad(pad) {
    var form = pad.closest('form');
    if (!form) return;
    var canvas = pad.querySelector('[data-canvas]');
    var input = form.querySelector('[data-graffiti-input]');
    var palette = pad.querySelector('[data-palette]');
    var brush = pad.querySelector('[data-brush]');
    var undoBtn = pad.querySelector('[data-undo]');
    var clearBtn = pad.querySelector('[data-clear]');
    var status = pad.querySelector('[data-graffiti-status]');
    if (!canvas || !input) return;

    var ctx = canvas.getContext('2d', { willReadFrequently: true });
    var width = canvas.width;
    var height = canvas.height;
    var drawing = false;
    var dirty = false;
    var lastX = 0;
    var lastY = 0;
    var currentColor = COLORS[0];
    var undoStack = [];

    function fillWhite() {
      ctx.save();
      ctx.fillStyle = '#ffffff';
      ctx.fillRect(0, 0, width, height);
      ctx.restore();
    }

    function setupContext() {
      ctx.lineCap = 'round';
      ctx.lineJoin = 'round';
      ctx.strokeStyle = currentColor;
      ctx.fillStyle = currentColor;
      ctx.lineWidth = brush ? Number(brush.value) : 4;
    }

    function setStatus(text) {
      if (status) status.textContent = text;
    }

    function pushUndo() {
      try {
        undoStack.push(ctx.getImageData(0, 0, width, height));
        if (undoStack.length > 20) undoStack.shift();
      } catch (e) {
        /* старые браузеры могут не дать getImageData — переживём */
      }
    }

    function pointFromEvent(event) {
      var rect = canvas.getBoundingClientRect();
      return {
        x: (event.clientX - rect.left) * (width / rect.width),
        y: (event.clientY - rect.top) * (height / rect.height)
      };
    }

    function startDraw(event) {
      event.preventDefault();
      pushUndo();
      drawing = true;
      var point = pointFromEvent(event);
      lastX = point.x;
      lastY = point.y;
      setupContext();
      ctx.beginPath();
      ctx.arc(lastX, lastY, ctx.lineWidth / 2, 0, Math.PI * 2);
      ctx.fill();
      if (canvas.setPointerCapture && event.pointerId !== undefined) {
        try { canvas.setPointerCapture(event.pointerId); } catch (e) {}
      }
    }

    function moveDraw(event) {
      if (!drawing) return;
      event.preventDefault();
      var point = pointFromEvent(event);
      setupContext();
      ctx.beginPath();
      ctx.moveTo(lastX, lastY);
      ctx.lineTo(point.x, point.y);
      ctx.stroke();
      lastX = point.x;
      lastY = point.y;
      dirty = true;
      setStatus('Рисунок готов. При отправке он станет PNG и прикрепится к записи.');
    }

    function endDraw(event) {
      if (!drawing) return;
      drawing = false;
      if (event && event.pointerId !== undefined && canvas.releasePointerCapture) {
        try { canvas.releasePointerCapture(event.pointerId); } catch (e) {}
      }
    }

    fillWhite();
    setupContext();

    canvas.addEventListener('pointerdown', startDraw);
    canvas.addEventListener('pointermove', moveDraw);
    canvas.addEventListener('pointerup', endDraw);
    canvas.addEventListener('pointercancel', endDraw);
    canvas.addEventListener('pointerleave', function (event) {
      if (drawing) endDraw(event);
    });

    if (palette) {
      COLORS.forEach(function (color, index) {
        var swatch = document.createElement('button');
        swatch.type = 'button';
        swatch.className = 'swatch' + (index === 0 ? ' active' : '');
        swatch.style.backgroundColor = color;
        swatch.title = color;
        swatch.setAttribute('aria-label', 'Цвет ' + color);
        swatch.addEventListener('click', function () {
          currentColor = color;
          var active = palette.querySelector('.swatch.active');
          if (active) active.classList.remove('active');
          swatch.classList.add('active');
          setupContext();
        });
        palette.appendChild(swatch);
      });
    }

    if (brush) {
      brush.addEventListener('input', function () {
        ctx.lineWidth = Number(brush.value);
      });
    }

    if (undoBtn) {
      undoBtn.addEventListener('click', function () {
        if (!undoStack.length) {
          setStatus('Отменять нечего — холст ещё чистый.');
          return;
        }
        var image = undoStack.pop();
        ctx.putImageData(image, 0, 0);
        dirty = true;
        setStatus('Шаг отменён.');
      });
    }

    if (clearBtn) {
      clearBtn.addEventListener('click', function () {
        pushUndo();
        fillWhite();
        dirty = false;
        input.value = '';
        setStatus('Холст очищен. Граффити не прикрепится.');
      });
    }

    form.addEventListener('submit', function (event) {
      if (!dirty) return;
      if (form.dataset.graffitiSubmitting === '1') return;
      event.preventDefault();
      form.dataset.graffitiSubmitting = '1';
      setStatus('Отправляю граффити на сервер...');

      canvas.toBlob(function (blob) {
        if (!blob) {
          form.dataset.graffitiSubmitting = '0';
          setStatus('Не удалось получить PNG. Попробуй другой браузер.');
          return;
        }
        var data = new FormData();
        data.append('file', blob, 'graffiti.png');
        fetch('/api/graffiti', {
          method: 'POST',
          body: data,
          credentials: 'same-origin'
        })
          .then(function (response) { return response.json(); })
          .then(function (result) {
            if (!result || !result.ok || !result.url) {
              throw new Error((result && result.error) || 'сервер отказал');
            }
            input.value = result.url;
            HTMLFormElement.prototype.submit.call(form);
          })
          .catch(function (error) {
            form.dataset.graffitiSubmitting = '0';
            setStatus('Ошибка: ' + error.message);
            window.alert('Не удалось прикрепить граффити: ' + error.message);
          });
      }, 'image/png');
    });
  }

  document.querySelectorAll('[data-graffiti-pad]').forEach(initPad);

  document.querySelectorAll('[data-graffiti-toggle]').forEach(function (button) {
    button.addEventListener('click', function () {
      var target = document.getElementById(button.dataset.graffitiToggle);
      if (!target) return;
      target.hidden = !target.hidden;
      if (!target.hidden && target.scrollIntoView) {
        target.scrollIntoView({ block: 'nearest' });
      }
    });
  });
})();
