(() => {
  'use strict';

  // Let the phone use the ordinary links without paying for a QR encoder.
  const box = document.querySelector('.app-code');
  if (box) {
    const wide = matchMedia('(min-width: 741px)');
    const showQR = () => {
      if (!wide.matches || box.dataset.requested) return;
      box.dataset.requested = '1';
      const lib = document.createElement('script');
      lib.src = box.dataset.qrScript;
      lib.onload = async () => {
        try {
          const canvas = box.querySelector('canvas');
          await window.QRCode.toCanvas(canvas, box.dataset.publicUrl, {
            margin: 4, scale: 10, errorCorrectionLevel: 'M',
            color: { dark: '#0e3027', light: '#ffffff' }
          });
          // The encoder sets pixel-sized inline styles. Keep the high resolution
          // bitmap but let the card and enlarged dialog choose their CSS size.
          canvas.removeAttribute('style');
          const large = document.querySelector('#app-qr canvas');
          large.width = canvas.width;
          large.height = canvas.height;
          large.getContext('2d').drawImage(canvas, 0, 0);
          box.querySelector('.code-placeholder').hidden = true;
          box.querySelector('.code-open').hidden = false;
        } catch { /* The public address remains visible. */ }
      };
      document.head.append(lib);
    };
    wide.addEventListener?.('change', showQR);
    showQR();
  }

  for (const copy of document.querySelectorAll('[data-copy-value]')) {
    const label = copy.querySelector('span');
    const original = label.textContent;
    const value = copy.dataset.copyValue;
    let timer;
    let field;
    copy.hidden = false;
    copy.addEventListener('click', async () => {
      try {
        await navigator.clipboard.writeText(value);
        label.textContent = '已复制';
        copy.dataset.copied = '1';
        clearTimeout(timer);
        timer = setTimeout(() => {
          label.textContent = original;
          delete copy.dataset.copied;
        }, 2400);
      } catch {
        if (!field) {
          field = document.createElement('textarea');
          field.className = 'copy-fallback';
          field.readOnly = true;
          field.value = value;
          field.setAttribute('aria-label', '请手动复制');
          copy.after(field);
        }
        label.textContent = '请手动复制';
        field.focus();
        field.select();
      }
    });
  }

  for (const photo of document.querySelectorAll('[data-preview]')) {
    photo.addEventListener('click', () => {
      const source = photo.querySelector('img');
      const full = document.querySelector('#phone-preview img');
      full.alt = source.alt;
      full.src = source.src;
      document.querySelector('#preview-title').textContent = photo.dataset.preview === 'files' ? '手机选稿' : '同步画面';
    });
  }

  // Both paths remain readable without JavaScript and can be linked independently.
  const links = document.querySelectorAll('.guide-switch a');
  if (!links.length) return;
  const selectRoute = () => {
    const active = location.hash === '#from-computer' ? '#from-computer' : '#from-phone';
    for (const link of links) {
      const selected = link.hash === active;
      document.querySelector(link.hash).hidden = !selected;
      if (selected) link.setAttribute('aria-current', 'true');
      else link.removeAttribute('aria-current');
    }
    document.querySelector('.guide-steps').classList.add('switchable');
  };
  for (const link of links) {
    link.addEventListener('click', event => {
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      history.replaceState(history.state, '', link.hash);
      selectRoute();
    });
  }
  selectRoute();
  window.addEventListener('hashchange', selectRoute);

  const demo = document.querySelector('.try-remote');
  const slides = [
    ['森林的语言','先请大家听一听风吹过树叶的声音。'],
    ['一棵树的四季','从春天的嫩芽，讲到深秋的落叶。'],
    ['山谷里的回声','邀请大家分享一次走进森林的经历。']
  ];
  let index = 0;
  demo.querySelector('.trial-buttons').hidden = false;
  for (const button of demo.querySelectorAll('[data-step]')) {
    button.addEventListener('click', () => {
      index += Number(button.dataset.step);
      demo.dataset.slide = String(index + 1);
      demo.querySelector('.trial-slide b').textContent = slides[index][0];
      demo.querySelector('.trial-slide small').textContent = '0' + (index + 1) + ' / 03';
      demo.querySelector('.trial-note span').textContent = '第 ' + (index + 1) + ' 页 · ' + slides[index][1];
      demo.querySelector('[data-step="-1"]').disabled = index === 0;
      demo.querySelector('[data-step="1"]').disabled = index === slides.length - 1;
    });
  }
})();
