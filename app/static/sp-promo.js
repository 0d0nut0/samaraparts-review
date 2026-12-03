/* Weighted, accessible, stock-aware carousel. No personal data. */
(() => {
    const root = document.querySelector('[data-sp-promo]');
    if (!root) return;
    const slides = [...root.querySelectorAll('[data-sp-slide]')];
    if (!slides.length) return;
    const controls = root.querySelector('[data-sp-controls]');
    const motion = matchMedia('(prefers-reduced-motion: reduce)');
    const seen = new Set();
    const groups = new Map();
    slides.forEach((s,i) => {
        const group = s.dataset.group;
        if (!groups.has(group)) groups.set(group, []);
        groups.get(group).push(i);
    });
    // 40 / 30 / 15 / 10 / 5 percent of automatic slots, if all are available.
    const slots = ['sp','iphone','sp','android','iphone','sp','stock','iphone','sp','android','sp','iphone','sp','accessories','iphone','sp','stock','android','sp','iphone'].filter(g=>groups.has(g));
    const sequence = [], offsets = new Map();
    // Two full rounds also distribute a group's multiple slides fairly.
    for (let round=0; round<2; round++) for (const group of slots) {
        const n = offsets.get(group) || 0, entries = groups.get(group);
        sequence.push(entries[n % entries.length]);
        offsets.set(group,n+1);
    }
    let cursor=0, index=0, paused=motion.matches, hover=false, focus=false, timer;
    let visible=!('IntersectionObserver' in window);
    const dots = controls ? [...controls.querySelectorAll('[data-sp-dot]')] : [];
    const duration=6500;
    function event(name, slide) {
        window.dataLayer=window.dataLayer||[];
        window.dataLayer.push({event:name,promotion_id:slide.dataset.spSlide,promotion_slot:'homepage_sp',promotion_group:slide.dataset.group});
    }
    function impression() {
        if (document.hidden || !visible) return;
        const slide=slides[index];
        if (!seen.has(slide)) { seen.add(slide); event('parts_promo_view',slide); }
    }
    function nextAuto() {
        if (sequence.length<2) return;
        cursor=(cursor+1)%sequence.length;
        show(sequence[cursor]);
    }
    function schedule() {
        clearTimeout(timer);
        root.classList.remove('sp-promo-playing');
        if (slides.length>1 && !paused && !hover && !focus && visible && !document.hidden) {
            // Restart the progress indicator with the dwell timer.
            void root.offsetWidth;
            root.classList.add('sp-promo-playing');
            timer=setTimeout(nextAuto,duration);
        }
    }
    function show(next) {
        const old=index;
        index=(next+slides.length)%slides.length;
        // Never hide the keyboard-focused CTA due to automatic rotation.
        if(old!==index && slides[old].contains(document.activeElement)) {
            controls?.querySelector('[data-sp-next]')?.focus();
        }
        slides.forEach((slide,i)=>{slide.hidden=i!==index;});
        root.dataset.theme=slides[index].dataset.theme||'sp';
        dots.forEach((dot,i)=>{if(i===index) dot.setAttribute('aria-current','true');else dot.removeAttribute('aria-current');});
        if(controls) controls.querySelector('[data-sp-position]').textContent=(index+1)+' / '+slides.length;
        impression(); schedule();
    }
    function manual(next) {
        show(next);
        const position=sequence.indexOf(index);
        if(position>=0)cursor=position;
    }
    slides.forEach(slide=>slide.querySelector('[data-sp-link]').addEventListener('click',()=>event('parts_promo_click',slide)));
    if(controls) {
        controls.hidden=false;
        const toggle=controls.querySelector('[data-sp-toggle]');
        function updateToggle() {
            toggle.textContent=paused?'▶':'Ⅱ';
            toggle.setAttribute('aria-pressed',String(paused));
            toggle.setAttribute('aria-label',paused?'Возобновить автоматическую смену':'Приостановить автоматическую смену');
            schedule();
        }
        controls.querySelector('[data-sp-prev]').addEventListener('click',()=>manual(index-1));
        controls.querySelector('[data-sp-next]').addEventListener('click',()=>manual(index+1));
        dots.forEach((dot,i)=>dot.addEventListener('click',()=>manual(i)));
        toggle.addEventListener('click',()=>{paused=!paused;updateToggle();});
        root.addEventListener('mouseenter',()=>{hover=true;schedule();});
        root.addEventListener('mouseleave',()=>{hover=false;schedule();});
        root.addEventListener('focusin',()=>{focus=true;schedule();});
        root.addEventListener('focusout',e=>{if(!root.contains(e.relatedTarget)){focus=false;schedule();}});
        root.addEventListener('keydown',e=>{if(e.key==='ArrowLeft'||e.key==='ArrowRight'){e.preventDefault();manual(index+(e.key==='ArrowRight'?1:-1));}});
        motion.addEventListener('change',e=>{if(e.matches){paused=true;updateToggle();}});
        updateToggle();
    }
    if('IntersectionObserver' in window)new IntersectionObserver(([entry])=>{
        visible=entry.isIntersecting&&entry.intersectionRatio>=0.5;
        impression();schedule();
    },{threshold:0.5}).observe(root);
    document.addEventListener('visibilitychange',()=>{impression();schedule();});
    show(0);
})();
