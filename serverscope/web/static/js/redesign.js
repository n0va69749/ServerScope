(() => {
  const toggle = document.getElementById('menu-toggle');
  const drawer = document.getElementById('site-drawer');
  const backdrop = document.getElementById('drawer-backdrop');
  const closeButton = document.getElementById('drawer-close');
  if (toggle && drawer && backdrop && closeButton) {
    const setOpen = (open) => {
      document.body.classList.toggle('drawer-open', open);
      toggle.setAttribute('aria-expanded', String(open));
      toggle.setAttribute('aria-label', open ? '메뉴 닫기' : '메뉴 열기');
      drawer.setAttribute('aria-hidden', String(!open));
      if (open) closeButton.focus();
      else toggle.focus();
    };
    toggle.addEventListener('click', () => setOpen(toggle.getAttribute('aria-expanded') !== 'true'));
    closeButton.addEventListener('click', () => setOpen(false));
    backdrop.addEventListener('click', () => setOpen(false));
    drawer.querySelectorAll('a').forEach((link) => link.addEventListener('click', () => setOpen(false)));
    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape' && document.body.classList.contains('drawer-open')) setOpen(false);
    });
  }

  const links = Array.from(document.querySelectorAll('.side-nav a[href^="#"]'));
  if (!links.length) return;
  const sections = links.map((link) => document.querySelector(link.getAttribute('href'))).filter(Boolean);
  const activate = (id) => links.forEach((link) => {
    const active = link.getAttribute('href') === '#' + id;
    link.classList.toggle('active', active);
    if (active) link.setAttribute('aria-current', 'location');
    else link.removeAttribute('aria-current');
  });
  links.forEach((link) => link.addEventListener('click', () => activate(link.getAttribute('href').slice(1))));
  if ('IntersectionObserver' in window && sections.length) {
    const observer = new IntersectionObserver((entries) => {
      const visible = entries.filter((entry) => entry.isIntersecting).sort((a,b) => b.intersectionRatio-a.intersectionRatio)[0];
      if (visible) activate(visible.target.id);
    }, {rootMargin:'-18% 0px -66% 0px',threshold:[0,.1,.25,.5]});
    sections.forEach((section) => observer.observe(section));
  }
})();
