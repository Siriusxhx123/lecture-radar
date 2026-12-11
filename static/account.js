document.querySelectorAll(".floating-poster img").forEach(image => {
  const show = () => image.classList.add("is-loaded");
  if (image.naturalWidth) show();
  else image.addEventListener("load", show, { once: true });
});

const password = document.getElementById("account-password");
const showPassword = document.getElementById("account-show-password");
showPassword.addEventListener("click", () => {
  const visible = password.type === "password";
  password.type = visible ? "text" : "password";
  showPassword.textContent = visible ? "隐藏" : "显示";
  showPassword.setAttribute("aria-pressed", String(visible));
});
