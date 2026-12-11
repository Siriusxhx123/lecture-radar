const password = document.getElementById("account-password");
const showPassword = document.getElementById("account-show-password");
showPassword.addEventListener("click", () => {
  const visible = password.type === "password";
  password.type = visible ? "text" : "password";
  showPassword.textContent = visible ? "隐藏" : "显示";
  showPassword.setAttribute("aria-pressed", String(visible));
});
