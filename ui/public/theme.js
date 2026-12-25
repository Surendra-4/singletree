// Applies the saved theme before first paint, so the page never flashes the other one. It is a
// file of its own because the server's Content-Security-Policy forbids inline scripts.
try {
  const theme = localStorage.getItem("singletree.theme");
  if (theme === "light" || theme === "dark") document.documentElement.dataset.theme = theme;
} catch {
  // Storage is blocked: the system theme applies.
}
