(() => {
  const qr = document.getElementById('instance-qr');
  const prompt = document.getElementById('instance-feedback');
  if (qr) {
    try {
      window.QRCode.toCanvas(qr, qr.dataset.target, {
        errorCorrectionLevel: 'M', scale: 9, margin: 4,
        color: {dark:'#113a32',light:'#ffffff'}
      }, error => {
        if (error) {
          qr.hidden = true;
          prompt.textContent = '连接码生成失败，请在 App 中输入本站地址。';
        }
      });
    } catch {
      qr.hidden = true;
      prompt.textContent = '请在 App 中输入本站地址。';
    }
  }
  const button = document.getElementById('copy-origin');
  button.addEventListener('click', async () => {
    const origin = document.getElementById('instance-origin');
    try {
      await navigator.clipboard.writeText(origin.textContent);
      button.textContent = '已复制';
    } catch {
      const range = document.createRange();
      range.selectNodeContents(origin);
      window.getSelection().removeAllRanges();
      window.getSelection().addRange(range);
      button.textContent = '请复制';
    }
  });
})();
