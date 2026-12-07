// Hide the page briefly while the optional opening animation loads.
// A failed module load must never prevent access to the tutoring interface.
(() => {
  if (location.pathname !== '/' || new URL(location.href).searchParams.get('intro') === '0') return;
  document.documentElement.classList.add('original-intro-pending');
  globalThis.__originalDemoIntroFallback = window.setTimeout(() => {
    document.documentElement.classList.remove('original-intro-pending');
  }, 5000);
})();
