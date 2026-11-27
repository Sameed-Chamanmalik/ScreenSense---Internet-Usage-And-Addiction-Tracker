document.addEventListener('DOMContentLoaded', () => {
  const params = new URLSearchParams(window.location.search);
  const d = params.get('domain');
  const r = params.get('reason');
  if (d) {
    const el = document.getElementById('domainText');
    if (el) el.textContent = d;
  }
  if (r) {
    const el = document.getElementById('reasonText');
    if (el) el.textContent = r;
  }

  const backBtn = document.getElementById('backBtn');
  if (backBtn) {
    backBtn.addEventListener('click', () => {
      if (window.history.length > 1) {
        window.history.back();
      } else {
        window.close();
      }
    });
  }
});
