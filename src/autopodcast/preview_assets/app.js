import {bindPlayer} from "./player.js";
import {renderSummary} from "./summary.js";
import {renderTranscript} from "./transcript.js";
import {initializeUpload} from "./upload.js";
import {node} from "./view.js";

const $ = (id) => document.getElementById(id);
const setStatus = (text) => { $("status").textContent = text; };
const player = bindPlayer({
  audio: $("player"), play: $("play-toggle"), mute: $("mute-toggle"),
  seek: $("seek"), volume: $("volume"), elapsed: $("elapsed"), duration: $("duration"),
}, setStatus);
let generation = 0;

// Same tab-scoped preference as the React preview, without storing episode data.
const timestampPreference = "autopodcast-summary-timestamps";
const timestamps = $("summary-timestamps");
const summaryPanel = timestamps.closest(".summary");
let showTimestamps = false;
try {
  showTimestamps = sessionStorage.getItem(timestampPreference) === "on";
} catch {
  // Default to reading without buttons if storage is unavailable.
}
timestamps.checked = showTimestamps;
summaryPanel.classList.toggle("show-timestamps", showTimestamps);
timestamps.addEventListener("change", () => {
  summaryPanel.classList.toggle("show-timestamps", timestamps.checked);
  try {
    sessionStorage.setItem(timestampPreference, timestamps.checked ? "on" : "off");
  } catch {
    // The switch works without persistence.
  }
});

async function json(route) {
  const response = await fetch(route, {cache: "no-store"});
  if (!response.ok) throw new Error("unavailable");
  return response.json();
}

async function openEpisode(episode, button, title, path = `episode/${episode.id}/`) {
  const fresh = ++generation;
  player.setSource(null);
  for (const tab of $("episodes").children) tab.removeAttribute("aria-current");
  button?.setAttribute("aria-current", "true");
  $("title").textContent = title;
  $("show").textContent = episode.show || "聆聽筆記";
  setStatus("正在讀取本機資料…");
  $("episode-meta").textContent = "";
  $("segments").replaceChildren();
  $("sections").replaceChildren();
  try {
    const data = await json(path + "data");
    if (fresh !== generation) return;
    if (data.version !== 1) throw new Error("unknown version");
    $("title").textContent = data.labels.title || title;
    $("show").textContent = data.labels.show || "聆聽筆記";
    if (button === null) $("title").scrollIntoView({block: "start"});
    const segmentsById = new Map(data.segments.map((segment) => [segment.id, segment]));
    const transcript = renderTranscript(data.segments, player.seekTo);
    const notes = renderSummary(data.sections, segmentsById, transcript.jumpTo);
    $("segments").replaceChildren(transcript.content);
    $("sections").replaceChildren(notes);
    $("episode-meta").textContent = `${data.segments.length} 段逐字稿`;
    player.setSource(path + "audio");
    setStatus("");
  } catch {
    if (fresh === generation) setStatus("無法讀取這集。請確認工作區已完成且未被其他指令鎖住。");
  }
}

async function start() {
  try {
    const episodes = await json("episodes.json");
    for (const episode of episodes) {
      const title = episode.title || `單集 ${episode.id + 1}`;
      const button = node("button", "", "episode-button");
      button.type = "button";
      const number = node("span", String(episode.id + 1).padStart(2, "0"), "episode-no");
      number.setAttribute("aria-hidden", "true");
      button.append(number, node("span", title, "episode-name"));
      button.addEventListener("click", () => openEpisode(episode, button, title));
      $("episodes").append(button);
    }
    if ($("episodes").firstElementChild) $("episodes").firstElementChild.click();
    else setStatus("尚未選擇已完成的單集。");
  } catch {
    setStatus("無法讀取單集列表。請重新從終端機開啟預覽網址。");
  }
}

start();
initializeUpload((workspace, title) => openEpisode({}, null, title, `imports/${workspace}/`));
