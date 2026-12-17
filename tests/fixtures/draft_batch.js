// Offline browser test. Replace transport and native prompts before the production script runs.
const pending = ['a','b','c'].map(id => ({
  draft_id:id.repeat(64), sha256:id.repeat(64)+'-digest', body:'Synthetic '+id, similar:[]
}));
const prompts = [], posts = [];
let approve = false;
window.confirm = message => { prompts.push(message); return approve; };
window.fetch = async (url, options) => {
  if (url === '/v1/ui/state') {
    const summary = {pending_drafts:pending.length, pending_tickets:0, pending_reviews:0,
      effective_tickets:0, calibration_reminder_tickets:30};
    return {ok:true, json:async () => ({summary, drafts:pending, tickets:[], history:[], products:[],
      proposals:[], reviews:[], embedding:{chunks:7, batches:2}})};
  }
  const data = JSON.parse(options.body);
  posts.push({url, data});
  if (data.items) {
    for (const item of data.items) {
      const index = pending.findIndex(d => d.draft_id===item.draft_id && d.sha256===item.sha256);
      if (index < 0) throw Error('Invalid draft snapshot');
      pending.splice(index,1);
    }
  }
  return {ok:true, json:async () => ({})};
};

window.addEventListener('load', async () => {
  const check = (ok, message) => { if (!ok) throw Error(message); };
  const tick = () => new Promise(resolve => setTimeout(resolve,0));
  const controls = () => {
    const panel = document.querySelector('#draft-selection');
    const [all,...rows] = panel.querySelectorAll('input[type=checkbox]');
    const [publish,discard] = panel.querySelectorAll('button');
    return {all,rows,publish,discard,count:panel.querySelector('output')};
  };
  function verify(n,total) {
    const {all,rows,publish,discard,count} = controls();
    check(rows.length===total && rows.filter(row=>row.checked).length===n, 'Row selection');
    check(all.disabled===(total===0) && all.checked===(n>0 && n===total), 'Select all');
    check(all.indeterminate===(n>0 && n<total), 'Partial selection');
    check(publish.disabled===!n && discard.disabled===!n, 'Batch buttons');
    check(count.textContent==='已选择 '+n+' 条，共 '+total+' 条', 'Live count');
  }
  try {
    await tick();
    document.querySelector('[data-panel="drafts"]').click();
    const {all,rows,publish,discard} = controls();
    verify(0,3);
    publish.click(); discard.click();
    check(!prompts.length && !posts.length, 'Empty selection sent');
    rows[0].click(); verify(1,3);
    all.click(); verify(3,3);
    all.click(); verify(0,3);
    rows.forEach(row=>row.click()); verify(3,3);
    rows[1].click(); verify(2,3);
    publish.click(); discard.click();
    check(prompts.length===2 && prompts[0].includes('确认放行 2 条') &&
      prompts[1].includes('确认丢弃 2 条') && !posts.length, 'Cancelled batch');
    verify(2,3);
    const expected = [pending[0],pending[2]].map(({draft_id,sha256})=>({draft_id,sha256}));
    approve=true;
    publish.click(); publish.click();
    await tick();
    check(prompts.length===3 && posts.length===1 && posts[0].url==='/v1/ui/publish' &&
      JSON.stringify(posts[0].data)===JSON.stringify({items:expected}), 'Publish selection only once');
    verify(0,1);
    controls().all.click(); verify(1,1);
    controls().discard.click();
    await tick();
    check(prompts.length===4 && prompts[3].includes('确认丢弃 1 条') &&
      posts.length===2 && posts[1].url==='/v1/ui/discard', 'Discard only');
    verify(0,0);
    approve=false;
    document.querySelector('#drafts section:last-child button').click();
    check(prompts.length===5 && prompts[4].includes('7 个去重片段，共 2 批') &&
      posts.length===2, 'Separate embedding confirmation');
    document.body.textContent='PASS';
  } catch (error) {
    document.body.textContent='FAIL '+error.message;
  }
});
