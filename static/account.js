const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
for (const poster of document.querySelectorAll(".floating-poster")) {
  const deck = JSON.parse(poster.dataset.deck);
  const face = poster.querySelector(".poster-face");
  const title = poster.querySelector(".poster-title");
  const sketch = poster.querySelector(".poster-sketch");
  let page = 0;
  let turning = false;
  poster.addEventListener("click", async () => {
    if (turning) return;
    turning = true;
    try {
      if (!reducedMotion.matches) {
        const out = face.animate([{ transform: "rotateY(0)" }, { transform: "rotateY(90deg)" }],
          { duration: 140, easing: "ease-in", fill: "forwards" });
        await out.finished;
        out.cancel();
      }
      page = (page + 1) % deck.length;
      const [name, shape] = deck[page];
      const label = name.replaceAll("\n", "");
      title.textContent = name;
      sketch.className = `poster-sketch ${shape}-sketch`;
      face.dataset.page = String(page);
      poster.setAttribute("aria-label", `${label}，翻到下一个主题`);
      document.getElementById("poster-announcement").textContent = `已翻到「${label}」`;
      if (!reducedMotion.matches) {
        await face.animate([{ transform: "rotateY(-90deg)" }, { transform: "rotateY(0)" }],
          { duration: 170, easing: "ease-out" }).finished;
      }
    } finally {
      turning = false;
    }
  });
}

const password = document.getElementById("account-password");
const showPassword = document.getElementById("account-show-password");
showPassword.addEventListener("click", () => {
  const visible = password.type === "password";
  password.type = visible ? "text" : "password";
  showPassword.textContent = visible ? "隐藏" : "显示";
  showPassword.setAttribute("aria-pressed", String(visible));
});
