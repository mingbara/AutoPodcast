export function node(tag, text = "", className = "") {
  const element = document.createElement(tag);
  element.textContent = text;
  element.className = className;
  return element;
}

export function clock(ms) {
  const seconds = Math.floor(ms / 1000);
  const pad = (n) => String(n).padStart(2, "0");
  const hours = Math.floor(seconds / 3600);
  return (hours ? `${hours}:` : "") + `${pad(Math.floor(seconds / 60) % 60)}:${pad(seconds % 60)}`;
}

export function timestampButton(segment, action, prefix = "跳到") {
  const stamp = clock(segment.start_ms);
  const button = node("button", stamp, "citation");
  button.type = "button";
  button.setAttribute("aria-label", `${prefix} ${stamp}，段落 ${segment.id}`);
  button.addEventListener("click", action);
  return button;
}
