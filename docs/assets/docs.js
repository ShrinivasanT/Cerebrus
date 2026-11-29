// Docs chrome: current page in the side nav, an outline built from h2s, copy buttons, mobile menu.
(() => {
  const here = location.pathname.split("/").pop() || "index.html";
  document.querySelectorAll(".side a").forEach((a) => {
    if (a.getAttribute("href") === here || (here === "index.html" && a.getAttribute("href") === "./")) a.setAttribute("aria-current", "page");
  });

  const outline = document.querySelector(".outline ul");
  const heads = [...document.querySelectorAll(".prose h2[id]")];
  if (outline) {
    outline.innerHTML = heads.map((h) => `<li><a href="#${h.id}">${h.textContent}</a></li>`).join("");
    const links = [...outline.querySelectorAll("a")];
    const io = new IntersectionObserver((entries) => {
      entries.forEach((e) => {
        if (!e.isIntersecting) return;
        links.forEach((l) => l.classList.toggle("on", l.getAttribute("href") === `#${e.target.id}`));
      });
    }, { rootMargin: "-80px 0px -70% 0px" });
    heads.forEach((h) => io.observe(h));
  }

  document.querySelectorAll(".prose pre").forEach((pre) => {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = "Copy";
    b.addEventListener("click", async () => {
      const text = [...pre.querySelector("code").childNodes].filter((n) => !(n.classList && n.classList.contains("c"))).map((n) => n.textContent).join("");
      try { await navigator.clipboard.writeText(text.trim()); b.textContent = "Copied"; } catch { b.textContent = "Select it"; }
      setTimeout(() => (b.textContent = "Copy"), 1500);
    });
    pre.appendChild(b);
  });

  document.querySelectorAll(".theme-toggle").forEach((b) => b.addEventListener("click", () => {
    const root = document.documentElement;
    const dark = root.dataset.theme ? root.dataset.theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
    root.dataset.theme = dark ? "light" : "dark";
    try { localStorage.setItem("cerebrus-theme", root.dataset.theme); } catch {}
  }));

  const toggle = document.querySelector(".menu-toggle");
  toggle?.addEventListener("click", () => {
    const open = document.body.classList.toggle("menu-open");
    toggle.setAttribute("aria-expanded", String(open));
  });
})();
