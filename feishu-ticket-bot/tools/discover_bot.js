// One atomic, guarded selection. No search input, fallback click or group activation.
({target, expected, activate}) => {
  if (location.href !== expected || document.visibilityState !== 'visible')
    return 'page_transition';
  const visible = node => {
    const r = node.getBoundingClientRect();
    return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
      r.top < innerHeight && r.left < innerWidth && getComputedStyle(node).visibility === 'visible';
  };
  const cards = [];
  for (const card of document.querySelectorAll('.a11y_feed_card_item[data-feed-active]')) {
    if (!visible(card) || card.closest('[role="dialog"],.feed-shortcut-item,[contenteditable=true]'))
      continue;
    const mains = card.querySelectorAll('.a11y_feed_card_main');
    if (mains.length !== 1) continue;
    const line = mains[0].firstElementChild?.firstElementChild?.firstElementChild;
    const title = line?.firstElementChild;
    if (!title || !visible(title) || title.innerText.trim() !== target) continue;
    cards.push({card,line,title});
  }
  if (!cards.length) return 'waiting_feed';
  if (cards.length !== 1) return 'ambiguous_feed';
  const {card,line,title} = cards[0];
  const tags = [...line.querySelectorAll('.ud__tag__content')].filter(visible);
  if (tags.length !== 1 || !['机器人','智能体','Bot'].includes(tags[0].innerText.trim()))
    return 'unverified_badge';
  if (card.closest('[data-chat-type="group"],[data-is-group="true"]') ||
      title.closest('a,button,input,textarea,[contenteditable=true]')) return 'blocked_feed';
  if (!activate) return 'verified_feed';
  title.click();
  return 'opening';
}
