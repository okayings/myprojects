/* Copy-only presentation adapter. The original game's files stay unchanged. */
(() => {
  if (window.strideRehabAdapter) return;
  window.strideRehabAdapter = true;
  const apply = () => {
    const one = (s) => document.querySelector(s);
    const assign = (s, value) => { const n=one(s); if(n && n.textContent!==value) n.textContent=value; };
    const journey=one('.journey-count span'); if(journey) assign('.journey-count span','步');
    const progress=one('.progress-track'); if(progress) progress.style.display='none';
    const scores=window.strideGarden && window.strideGarden.state.training_score;
    const adaptive=scores && scores.adaptive;
    if (!adaptive) return;
    assign('#recent-score-card > div > span','近期步态评分');
    assign('#stage-score-card > div > span','训练目标评分');
    assign('#stage-score-status', adaptive.reference_seconds ?
      `训练参考 V${adaptive.version} · ${adaptive.reference_seconds.toFixed(2)} s` : '正在建立参考');
    for (const side of ['left','right']) {
      if(adaptive.reference_seconds) assign('#'+side+'-reference-label',`训练参考 V${adaptive.version} · ${adaptive.reference_seconds.toFixed(2)} s`);
    }
    const stage=one('#stage-score-card'); if(stage) stage.title='按该周期所属训练参考版本评分；保留初始参考比较分，调整前的数据保持原分数。';
  };
  const observer=new MutationObserver(apply);
  observer.observe(document.body,{childList:true,subtree:true});
  apply();
})();
