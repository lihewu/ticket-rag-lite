// Read a single verified bot conversation. Do not inspect the sidebar or message text.
({target, expected}) => {
  if (location.href !== expected || document.visibilityState !== 'visible')
    return {state: 'page_transition'};

  const visible = el => {
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 &&
      r.top < innerHeight && r.left < innerWidth && getComputedStyle(el).visibility === 'visible';
  };
  const find = (root, css) => Array.from(root.querySelectorAll(css)).filter(visible);
  const skip = 'aside,nav,[role="dialog"],[role="navigation"],[role="listbox"],' +
    '[contenteditable=true],[data-chat-type="group"],[data-is-group="true"]';
  const paneCSS = '.page-content-messenger-chat .lark-chat-right .chatContainer.p2pChat';
  const panes = find(document, paneCSS).filter(e => !e.closest(skip));
  if (panes.length !== 1) return {state:'waiting_direct_chat'};
  const boxes = find(panes[0], '.chatContainer_contentWrapper');
  if (boxes.length !== 1) return {state:'waiting_header'};
  const box = boxes[0];
  const headers = find(box, '.chatContainer__headerWrapper');
  if (headers.length !== 1 || headers[0].closest(skip)) return {state:'waiting_header'};
  const head = headers[0];
  const titles = find(head, '.chatWindow_header_title');
  if (titles.length !== 1 || titles[0].innerText.trim() !== target)
    return {state:'waiting_target'};
  // The avatar itself may be collapsed in compact layouts.
  if (head.querySelectorAll('.chatWindow_leftContent-bot').length !== 1)
    return {state:'waiting_bot_badge'};
  const lists = find(box, '.chatMainContent .chatMessages .messageList');
  if (lists.length !== 1 || lists[0].closest(skip)) return {state:'waiting_list'};
  const list = lists[0];
  if (list.getAttribute('aria-busy') === 'true') return {state:'loading'};
  const chats = new Set([panes[0],box,head,list].map(e=>e.getAttribute('data-chat-id')).filter(Boolean));
  if (chats.size>1) return {state:'blocked_scope'};

  const rows = find(list, '.messageList-row-wrapper .messageItem-wrapper')
    .filter(e=>!e.closest('blockquote,.message-content,[class*="quote" i]') && !e.closest(skip));
  if (!rows.length) return {state:'waiting_stable_id'};
  const messages = [];
  const hints = new Set();
  for (const row of rows) {
    const id = row.getAttribute('data-id');
    if (!id || !/^[a-zA-Z0-9_.:-]{1,128}$/.test(id)) return {state:'invalid_id'};
    const items = [...row.querySelectorAll('.message-item')].filter(e =>
      e.closest('.messageItem-wrapper') === row &&
      !e.closest('blockquote,.message-content,[class*="quote" i]'));
    let who = 'unknown';
    if (items.length === 1 && items[0].matches('.message-is-p2p')) {
      const item = items[0];
      const self = item.matches('.message-self');
      const other = item.matches('.message-other');
      if (self !== other) who = self ? 'self' : 'other';
    }
    hints.add('row_' + who);
    messages.push({id, who});
  }
  if (new Set(messages.map(m=>m.id)).size !== messages.length) return {state:'duplicate_id'};
  return {state:'ready', chat:[...chats][0] || '', messages, hints:[...hints]};
}
