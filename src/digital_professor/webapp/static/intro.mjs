import {initParticleIntro} from '/static/particle-intro.mjs';

// The opening screen is independent of the original demo's course and session.
export function mountOriginalIntro({document=globalThis.document, window=globalThis.window,
  location=globalThis.location, animate=initParticleIntro, Observer=globalThis.MutationObserver}={}) {
  const root=document.documentElement;
  window.clearTimeout(globalThis.__originalDemoIntroFallback);
  root.classList.remove('original-intro-pending');
  if(!['/'].includes(location.pathname)||new URL(location.href).searchParams.get('intro')==='0')return null;
  const previousFocus=document.activeElement;
  const overlay=document.createElement('section');
  overlay.className='original-intro';
  overlay.id='original-demo-intro';
  overlay.setAttribute('role','dialog');
  overlay.setAttribute('aria-modal','true');
  overlay.setAttribute('aria-labelledby','original-intro-title');
  overlay.innerHTML='<canvas aria-hidden="true"></canvas><h2 id="original-intro-title" class="original-intro-title">Learn differently.</h2><div class="original-intro-header"><span class="original-intro-brand">Digital Tutor</span><button class="original-intro-skip" type="button">Skip intro</button></div><div class="original-intro-footer"><button class="original-intro-enter" type="button">Enter demo</button><p class="original-intro-hint">Press Enter to begin</p></div>';
  const enter=overlay.querySelector('.original-intro-enter');
  const skip=overlay.querySelector('.original-intro-skip');
  const inertBefore=new Map();
  const block=element=>{
    if(element===overlay||inertBefore.has(element))return;
    inertBefore.set(element,Boolean(element.inert));
    element.inert=true;
  };
  for(const child of document.body.children)block(child);
  const observer=Observer?new Observer(records=>{
    for(const record of records)for(const child of record.addedNodes||[])if(child.nodeType===1)block(child);
  }):null;
  observer?.observe(document.body,{childList:true});
  document.body.appendChild(overlay);
  root.classList.add('original-intro-open');
  let animation=null, closed=false, finished=false, autoTimer=0, fadeTimer=0;
  const reduced=window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  function finish({restoreFocus=true}={}) {
    if(finished)return;
    finished=true;
    window.clearTimeout(autoTimer);
    window.clearTimeout(fadeTimer);
    overlay.hidden=true;
    overlay.remove();
    observer?.disconnect();
    for(const [element,inert] of inertBefore)element.inert=inert;
    inertBefore.clear();
    root.classList.remove('original-intro-open');
    document.removeEventListener('keydown',onKey,true);
    window.removeEventListener('pagehide',onPageHide);
    if(restoreFocus){
      const target=previousFocus&&previousFocus!==document.body&&previousFocus.isConnected?previousFocus:document.querySelector('.side button.active');
      target?.focus({preventScroll:true});
    }
  }
  function close(immediate=false,{restoreFocus=true}={}) {
    if(closed){if(immediate)finish({restoreFocus});return;}
    closed=true;
    window.clearTimeout(autoTimer);
    window.clearTimeout(fadeTimer);
    animation?.destroy();animation=null;
    if(immediate||reduced)finish({restoreFocus});
    else{overlay.classList.add('is-leaving');fadeTimer=window.setTimeout(()=>finish({restoreFocus}),650);}
  }
  function onKey(event) {
    if(closed)return;
    if(['Escape','Enter'].includes(event.key)){event.preventDefault();event.stopPropagation();close();}
    else if(event.key==='Tab'){
      event.preventDefault();
      const buttons=[skip,enter],index=buttons.indexOf(document.activeElement);
      buttons[(index+(event.shiftKey?-1:1)+buttons.length)%buttons.length].focus();
    }
  }
  function onPageHide(){close(true,{restoreFocus:false});}
  enter.addEventListener('click',()=>close());
  skip.addEventListener('click',()=>close());
  document.addEventListener('keydown',onKey,true);
  window.addEventListener('pagehide',onPageHide);
  enter.focus({preventScroll:true});
  try{
    const controller=animate(overlay,{text:'Learn differently.',color:'#2563eb',onUnavailable:()=>close(true)});
    if(closed)controller?.destroy();
    else{animation=controller;autoTimer=window.setTimeout(()=>close(),reduced?1200:8200);}
  }catch{close(true);}
  return {close,overlay};
}

if(globalThis.document&&globalThis.window)mountOriginalIntro();
