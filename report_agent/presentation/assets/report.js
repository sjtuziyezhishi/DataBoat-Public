'use strict';
(() => {
  const rows = Array.from(document.querySelectorAll('tbody tr'));
  const pager = document.querySelector('.pager');
  const input = document.getElementById('snapshot-filter');
  const countLabel = document.getElementById('filter-count');
  const prev = document.getElementById('prev'), next = document.getElementById('next');
  const texts = rows.map(row => row.textContent.toLowerCase());
  const queryColumn = document.getElementById('query-column');
  let page = 0;
  let matching = rows.map((_, i) => i);
  const show = () => {
    const pages = Math.max(1, Math.ceil(matching.length / 50));
    page = Math.min(page, pages - 1);
    const visible = new Set(matching.slice(page * 50, (page + 1) * 50));
    rows.forEach((row, i) => { row.hidden = !visible.has(i); });
    document.getElementById('page').textContent = `${page + 1} / ${pages}`;
    countLabel.textContent = `Current snapshot table: ${matching.length} / ${rows.length} rows`;
    prev.disabled = page === 0;
    next.disabled = page === pages - 1;
    pager.hidden = matching.length <= 50;
  };
  const filter = () => {
    const term = input.value.toLowerCase();
    matching = texts.flatMap((text, i) => {
      const value=queryColumn && queryColumn.value!=='' ? rows[i].cells[Number(queryColumn.value)].textContent.toLowerCase() : text;
      return value.includes(term) ? [i] : [];
    });
    page = 0;
    show();
  };
  input.addEventListener('input', filter);
  if(queryColumn)queryColumn.addEventListener('change',filter);
  document.getElementById('query-submit')?.addEventListener('click',filter);
  prev.addEventListener('click', () => { if (page > 0) { page--; show(); } });
  next.addEventListener('click', () => { if ((page + 1) * 50 < matching.length) { page++; show(); } });
  show();
})();
