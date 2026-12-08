document.querySelectorAll('a[href="#software-download"]').forEach(a => a.addEventListener('click', () => {
  document.querySelector('#software-download details').open = true;
}));
function openReferencedQuestion() {
  const target = document.getElementById(location.hash.slice(1));
  if (target?.matches('details')) target.open = true;
}
window.addEventListener('hashchange', openReferencedQuestion);
openReferencedQuestion();
