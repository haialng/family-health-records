/* Local-only documentation helpers. Never submits text or fetches a remote service. */
(() => {
  'use strict';
  document.querySelectorAll('.tutorial-content pre').forEach((block) => {
    const code = block.querySelector('code');
    if (!code) return;
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'tutorial-copy';
    button.textContent = '复制代码';
    button.setAttribute('aria-label', '复制这段代码');
    button.addEventListener('click', async () => {
      try {
        await navigator.clipboard.writeText(code.textContent);
        button.textContent = '已复制';
      } catch (_) {
        // Selecting the existing code supports browsers without Clipboard permission.
        const selection = window.getSelection();
        const range = document.createRange();
        range.selectNodeContents(code);
        selection.removeAllRanges();
        selection.addRange(range);
        button.textContent = '已选中，请手动复制';
      }
      setTimeout(() => { button.textContent = '复制代码'; }, 2500);
    });
    block.prepend(button);
  });
})();
