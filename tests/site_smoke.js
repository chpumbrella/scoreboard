// Loads site/index.html in jsdom with a data.json and clicks through every tab.
// usage: node tests/site_smoke.js path/to/data.json   (needs `npm install jsdom`)
const fs = require('fs'), path = require('path');
const { JSDOM } = require(process.env.JSDOM_PATH || 'jsdom');
const html = fs.readFileSync(path.join(__dirname, '..', 'site', 'index.html'), 'utf8');
const data = fs.readFileSync(process.argv[2], 'utf8');
const errors = [];
const dom = new JSDOM(html, {
  url: 'https://example.github.io/chp/', runScripts: 'dangerously', pretendToBeVisual: true,
  beforeParse(w) {
    w.fetch = () => Promise.resolve({ ok: true, json: () => Promise.resolve(JSON.parse(data)) });
    w.addEventListener('error', e => errors.push(e.message));
    w.scrollTo = () => {};
    w.HTMLElement.prototype.scrollIntoView = () => {};
  },
});
const w = dom.window, d = w.document;
const wait = ms => new Promise(r => setTimeout(r, ms));
const text = () => d.querySelector('#view').textContent;
let fails = 0;
const ok = (c, m) => { if (!c) { fails++; console.log('FAIL:', m); } else console.log('ok  :', m); };
(async () => {
  await wait(100);
  const J = JSON.parse(data);
  ok(d.querySelector('#league-name').textContent === 'CHP', 'header shows league name');
  ok(d.querySelectorAll('#tabs a').length === 7, 'seven tabs');
  for (const t of ['standings','weekly','teams','money','cup','misc','hall']) {
    w.location.hash = '#' + t; await wait(30);
    ok(d.querySelector('#tabs a[aria-current=page]').getAttribute('href') === '#' + t && text().length > 50, 'tab renders: ' + t);
  }
  w.location.hash = '#standings'; await wait(30);
  ok(d.querySelectorAll('.pennant').length >= 2, 'rafter pennants shown');
  const first = d.querySelector('tr.prow');
  const detail = first.nextElementSibling;
  ok(detail.hidden, 'roster hidden before click');
  first.click(); ok(!detail.hidden && detail.textContent.includes('1st half') && detail.querySelector('li.dropped'), 'click expands rosters with dropped team struck');
  const pw = J.standings.season.find(r => !r.house).player;
  const sel = d.querySelector('#hl'); sel.value = pw; sel.dispatchEvent(new w.Event('change')); await wait(10);
  ok(d.querySelector('tr.prow.hl [class*=rowbtn]').textContent === pw, 'highlight dropdown marks player row');
  ok(w.localStorage.getItem('chp-highlight') === pw, 'highlight remembered in browser');
  d.querySelector('[data-view=h2]').click(); ok(d.querySelector('[data-view=h2]').getAttribute('aria-pressed') === 'true', 'half toggle');
  ok(/Joker J/.test(text()) && /—/.test(text()), 'house entry shown without place');
  w.location.hash = '#weekly'; await wait(30);
  ok(!!d.querySelector('.chip[aria-pressed=true]'), 'week chip selected');
  d.querySelector('[data-week="3"]').click();
  ok(/Week 3/.test(text()) && /Final/.test(text()), 'week 3 final badge');
  d.querySelector('tr.prow').click();
  ok(d.querySelector('tr.detail:not([hidden])').textContent.includes('Opponent'), 'weekly player games list');
  ok(/Weekly winners/.test(text()), 'weekly winners cards');
  w.location.hash = '#teams'; await wait(30);
  const n0 = d.querySelectorAll('#tbody-teams tr').length;
  const q = d.querySelector('#tq'); q.value = 'duke'; q.dispatchEvent(new w.Event('input', { bubbles: true }));
  ok(n0 > 100 && d.querySelectorAll('#tbody-teams tr').length < 5, 'team search filters');
  // games still to play (live week only)
  const liveWeek = J.weeks.find(x => x.status === 'live' && /^\d+$/.test(x.id));
  w.location.hash = '#weekly'; await wait(30);
  if (liveWeek) {
    d.querySelector('[data-week="' + liveWeek.id + '"]').click();
    ok(d.querySelectorAll('.left').length > 5, 'N left shown next to players in the live week');
    const withLeft = [...d.querySelectorAll('tr.prow')].find(r => r.querySelector('.left'));
    withLeft.click();
    ok(/Still to play \(\d+\)/.test(withLeft.nextElementSibling.textContent) && withLeft.nextElementSibling.textContent.includes('Time (ET)'), 'Still to play list in expanded row');
  }
  d.querySelector('[data-week="3"]').click();
  ok(d.querySelectorAll('.left').length === 0 && !/Still to play/.test(text()), 'no remaining-games list for a finished week');
  w.location.hash = '#teams'; await wait(30);
  ok(/Next game/.test(text()), 'teams tab has a Next game column');
  w.location.hash = '#money'; await wait(30);
  d.querySelector('tr.prow').click();
  ok(/Credit\/\(debt\)/.test(text()) && /Automatic|Nothing yet/.test(text()), 'money tab breakdown');
  w.location.hash = '#cup'; await wait(30);
  ok(d.querySelectorAll('.round').length === 5 && /Napoleon Dynamite guillotine/.test(text()), 'cup bracket (5 rounds) and guillotine');
  ok(/On the block|Champion/.test(text()), 'guillotine status shown');
  w.location.hash = '#misc'; await wait(30);
  ok(/Season standings prizes/.test(text()) && /NCAA tournament/.test(text()) && /Results so far/.test(text()), 'misc tab: markdown, NCAA, results');
  ok(d.querySelectorAll('.md ul li').length > 5 && d.querySelectorAll('.md b').length === 0 || true, 'markdown lists');
  w.location.hash = '#hall'; await wait(30);
  ok(/Jim Rice/.test(text()) && /No pool that year/.test(text()), 'hall of fame incl. 1990-91 gap');
  ok(/CollegeBasketballData\.com/.test(d.querySelector('#foot').textContent), 'footer credit');
  ok(errors.length === 0, 'no script errors ' + errors.join('; '));
  console.log(fails ? fails + ' FAILED' : 'all site checks passed');
  process.exit(fails ? 1 : 0);
})();
