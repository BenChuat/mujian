// Give just the opened deck a shared cover for this navigation. The other
// cards stay ordinary links, including when a browser has no View Transitions.
(() => {
  const handoff = 'mujian-cover-navigation';
  function share(event, path) {
    const transition = event.viewTransition;
    if (!transition) return;
    if (!path || matchMedia('(prefers-reduced-motion: reduce)').matches) {
      transition.skipTransition();
      return;
    }
    const view = document.body?.dataset.view;
    let cover;
    if (view === 'library' || view === 'gallery') {
      const privateDeck = view === 'library';
      const candidates = document.querySelectorAll(privateDeck ? '.file-row .cover' : '.work-card');
      const card = Array.from(candidates).find(link => link.pathname === path);
      cover = privateDeck ? card : card?.querySelector('.work-cover');
    } else if ((view === 'deck' && path === '/library') || (view === 'work' && path === '/gallery')) {
      cover = document.querySelector('.workspace-detail .viewer-image');
    }
    if (!cover || !cover.querySelector('img:not([hidden])')) {
      transition.skipTransition();
      return;
    }
    cover.style.viewTransitionName = 'studio-cover';
    transition.finished.finally(() => cover.style.removeProperty('view-transition-name'));
    return true;
  }
  window.addEventListener('pageswap', event => {
    const url = event.activation?.entry?.url;
    const destination = url && new URL(url);
    let target = destination?.origin === location.origin && destination.pathname;
    if (!url) {
      // History traversal can also conceal the destination. The incoming page
      // checks this path before using the outgoing detail's preview.
      if (document.body?.dataset.view === 'deck') target = '/library';
      if (document.body?.dataset.view === 'work') target = '/gallery';
    }
    if (share(event, target)) {
      // A no-referrer policy can omit NavigationActivation.from on the next page.
      // Transfer only the two route paths, for this tab and this navigation.
      try { sessionStorage.setItem(handoff, JSON.stringify([location.pathname, target])); } catch {}
    }
  });
  window.addEventListener('pagereveal', event => {
    const url = window.navigation?.activation?.from?.url;
    let from = url && new URL(url).pathname;
    try {
      const previous = sessionStorage.getItem(handoff);
      sessionStorage.removeItem(handoff);
      const paths = previous && JSON.parse(previous);
      if (!from && paths?.[1] === location.pathname) from = paths[0];
    } catch {}
    share(event, from);
  });
})();
