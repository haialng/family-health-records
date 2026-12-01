'use strict';
document.querySelector('[data-copy-key]')?.addEventListener('click', async () => {
  const text = document.querySelector('#recovery-key').textContent;
  try { await navigator.clipboard.writeText(text); document.querySelector('#key-copy-status').textContent = '已复制，请粘贴并保存在安全位置。'; }
  catch (_) { document.querySelector('#key-copy-status').textContent = '无法自动复制，请选中密钥手动复制。'; }
});
document.querySelector('[data-print-key]')?.addEventListener('click', () => window.print());
