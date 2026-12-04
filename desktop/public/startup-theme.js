(() => {
  let theme;
  try {
    theme = localStorage.getItem('liancode.theme');
  } catch {
    // WebViews with storage disabled still honor the system preference.
  }
  document.documentElement.dataset.theme = ['light', 'warm', 'dark'].includes(theme)
    ? theme : matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
  addEventListener('DOMContentLoaded', () => {
    requestAnimationFrame(() => requestAnimationFrame(() => {
      void window.__TAURI__?.core.invoke('show_prepared_window').catch(console.error);
    }));
  }, {once: true});
})();
