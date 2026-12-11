export function clock(seconds: number): string {
  const whole = Math.floor(seconds);
  const pad = (value: number) => String(value).padStart(2, "0");
  const hours = Math.floor(whole / 3600);
  return `${hours ? `${hours}:` : ""}${pad(Math.floor(whole / 60) % 60)}:${pad(whole % 60)}`;
}

export function seekOffset(key: string): number | undefined {
  switch (key) {
    case "ArrowLeft":
    case "ArrowDown":
      return -5;
    case "ArrowRight":
    case "ArrowUp":
      return 5;
    case "PageDown":
      return -30;
    case "PageUp":
      return 30;
    default:
      return undefined;
  }
}
