document.addEventListener("DOMContentLoaded", () => {
  const toggle = document.querySelector(".menu-toggle");
  const nav = document.querySelector(".main-nav");
  if (toggle && nav) {
    toggle.addEventListener("click", () => {
      const open = nav.classList.toggle("is-open");
      toggle.setAttribute("aria-expanded", String(open));
    });
  }
});

document.addEventListener("DOMContentLoaded", () => {
  const main = document.getElementById("main-photo");
  document.querySelectorAll(".thumb").forEach((btn) => {
    btn.addEventListener("click", () => { if (main) main.src = btn.dataset.src; });
  });
});
