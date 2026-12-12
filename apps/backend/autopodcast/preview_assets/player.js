import {clock} from "./view.js";

export function bindPlayer({audio, play, mute, seek, volume, elapsed, duration}, setStatus) {
  let sourceVersion = 0;
  let pendingSeek = null;

  function syncTransport() {
    const length = Number.isFinite(audio.duration) && audio.readyState >= 1 ? audio.duration : 0;
    const time = length ? Math.min(audio.currentTime, length) : 0;
    const playing = !audio.paused && !audio.ended;
    play.disabled = !audio.hasAttribute("src") || Boolean(audio.error);
    seek.disabled = play.disabled || !length;
    mute.disabled = play.disabled;
    volume.disabled = play.disabled;
    volume.value = String(Math.round(audio.volume * 100));
    play.classList.toggle("is-playing", playing);
    play.setAttribute("aria-label", playing ? "暫停" : "播放");
    mute.setAttribute("aria-pressed", String(audio.muted));
    seek.max = String(length);
    seek.value = String(time);
    const start = clock(time * 1000);
    const end = length ? clock(length * 1000) : "--:--";
    elapsed.textContent = start;
    duration.textContent = end;
    seek.setAttribute("aria-valuetext", `${start}，總長 ${end}`);
  }

  function applySeek() {
    if (audio.readyState < 1 || !Number.isFinite(audio.duration) || pendingSeek === null) return;
    audio.currentTime = Math.min(pendingSeek, audio.duration);
    pendingSeek = null;
    syncTransport();
  }

  for (const event of ["durationchange", "timeupdate", "play", "pause", "ended", "volumechange", "emptied"]) {
    audio.addEventListener(event, syncTransport);
  }
  audio.addEventListener("loadedmetadata", () => {
    applySeek();
    syncTransport();
  });
  audio.addEventListener("error", () => {
    syncTransport();
    if (audio.hasAttribute("src")) setStatus("無法載入音訊。請重選單集，或重新開啟預覽。");
  });
  play.addEventListener("click", async () => {
    if (!audio.paused && !audio.ended) {
      audio.pause();
      return;
    }
    const current = sourceVersion;
    try {
      await audio.play();
      if (current === sourceVersion) setStatus("");
    } catch (error) {
      if (current === sourceVersion && error.name !== "AbortError") {
        setStatus("無法開始播放。請重選單集後再試。");
      }
    }
  });
  mute.addEventListener("click", () => { audio.muted = !audio.muted; });
  volume.addEventListener("input", () => {
    audio.volume = Number(volume.value) / 100;
    if (audio.volume > 0) audio.muted = false;
  });
  seek.addEventListener("input", () => {
    if (!seek.disabled) audio.currentTime = Number(seek.value);
  });
  seek.addEventListener("keydown", (event) => {
    const change = {ArrowLeft: -5, ArrowDown: -5, ArrowRight: 5, ArrowUp: 5, PageDown: -30, PageUp: 30};
    if (seek.disabled || !Object.hasOwn(change, event.key)) return;
    event.preventDefault();
    audio.currentTime = Math.max(0, Math.min(audio.duration, audio.currentTime + change[event.key]));
    syncTransport();
  });

  return {
    setSource(url) {
      sourceVersion += 1;
      pendingSeek = null;
      if (url === null) {
        audio.pause();
        audio.removeAttribute("src");
        audio.load();
      } else {
        audio.src = url;
      }
      syncTransport();
    },
    seekTo(ms) {
      pendingSeek = ms / 1000;
      applySeek();
    },
  };
}
