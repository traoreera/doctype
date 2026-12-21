// Posé AVANT le premier paint par index.html : le thème choisi évite le flash clair/sombre au chargement.
// Même clé et même règle que src/lib/theme.ts (on LIT, on n'écrit rien) ; tout échec laisse le thème système.
try {
  var m = localStorage.getItem('xdt.desk.theme')
  if (m === 'dark' || (m !== 'light' && matchMedia('(prefers-color-scheme: dark)').matches)) document.documentElement.classList.add('app-dark')
} catch (e) {}
