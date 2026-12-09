"use strict";

const $ = (id) => document.getElementById(id);
const player = $("player");
const play = $("play-toggle");
const mute = $("mute-toggle");
const seek = $("seek");
const volume = $("volume");
const names = new Map(Object.entries({
  tldr: "速讀", executive_summary: "摘要", detailed_summary: "詳細整理",
  key_points: "重點", references: "參考", critical_analysis: "分析",
  actionable_insights: "行動建議", open_questions: "待釐清問題",
  chapters: "章節", concepts: "概念", claims: "主張", quotes: "原文引文",
}));
const claims = new Map(Object.entries({speaker_claim: "講者主張", unverified: "未查證", inference: "推論"}));
let generation = 0;
let pendingSeek = null;
let selected = null;

function node(tag, text = "", className = "") {
  const element = document.createElement(tag);
  element.textContent = text;
  element.className = className;
  return element;
}

function clock(ms) {
  const seconds = Math.floor(ms / 1000);
  const pad = (n) => String(n).padStart(2, "0");
  const hours = Math.floor(seconds / 3600);
  return (hours ? `${hours}:` : "") + `${pad(Math.floor(seconds / 60) % 60)}:${pad(seconds % 60)}`;
}

function syncTransport() {
  const duration = Number.isFinite(player.duration) && player.readyState >= 1 ? player.duration : 0;
  const time = duration ? Math.min(player.currentTime, duration) : 0;
  const playing = !player.paused && !player.ended;
  play.disabled = !player.hasAttribute("src") || Boolean(player.error);
  seek.disabled = play.disabled || !duration;
  mute.disabled = play.disabled;
  volume.disabled = play.disabled;
  volume.value = String(Math.round(player.volume * 100));
  play.classList.toggle("is-playing", playing);
  play.setAttribute("aria-label", playing ? "暫停" : "播放");
  mute.setAttribute("aria-pressed", String(player.muted));
  seek.max = String(duration);
  seek.value = String(time);
  const elapsed = clock(time * 1000);
  const end = duration ? clock(duration * 1000) : "--:--";
  $("elapsed").textContent = elapsed;
  $("duration").textContent = end;
  seek.setAttribute("aria-valuetext", `${elapsed}，總長 ${end}`);
}

function applySeek() {
  if (player.readyState < 1 || !Number.isFinite(player.duration) || pendingSeek === null) return;
  player.currentTime = Math.min(pendingSeek, player.duration);
  pendingSeek = null;
  syncTransport();
}

for (const event of ["durationchange", "timeupdate", "play", "pause", "ended", "volumechange", "emptied"]) {
  player.addEventListener(event, syncTransport);
}
player.addEventListener("loadedmetadata", () => {
  applySeek();
  syncTransport();
});
player.addEventListener("error", () => {
  syncTransport();
  if (player.hasAttribute("src")) $("status").textContent = "無法載入音訊。請重選單集，或重新開啟預覽。";
});
play.addEventListener("click", async () => {
  if (!player.paused && !player.ended) {
    player.pause();
    return;
  }
  const current = generation;
  try {
    await player.play();
    if (current === generation) $("status").textContent = "";
  } catch (error) {
    if (current === generation && error.name !== "AbortError") {
      $("status").textContent = "無法開始播放。請重選單集後再試。";
    }
  }
});
mute.addEventListener("click", () => { player.muted = !player.muted; });
volume.addEventListener("input", () => {
  player.volume = Number(volume.value) / 100;
  if (player.volume > 0) player.muted = false;
});
seek.addEventListener("input", () => {
  if (!seek.disabled) player.currentTime = Number(seek.value);
});
seek.addEventListener("keydown", (event) => {
  const change = {ArrowLeft: -5, ArrowDown: -5, ArrowRight: 5, ArrowUp: 5, PageDown: -30, PageUp: 30};
  if (seek.disabled || !Object.hasOwn(change, event.key)) return;
  event.preventDefault();
  player.currentTime = Math.max(0, Math.min(player.duration, player.currentTime + change[event.key]));
  syncTransport();
});

function jump(segment, highlight) {
  if (selected) {
    selected.classList.remove("active");
    selected.querySelector("button").removeAttribute("aria-current");
  }
  selected = highlight;
  selected.classList.add("active");
  selected.querySelector("button").setAttribute("aria-current", "location");
  selected.scrollIntoView({block: "nearest"});
  pendingSeek = segment.start_ms / 1000;
  applySeek();
}

function timestamp(segment, action, prefix = "跳到") {
  const stamp = clock(segment.start_ms);
  const button = node("button", stamp, "citation");
  button.type = "button";
  button.setAttribute("aria-label", `${prefix} ${stamp}，段落 ${segment.id}`);
  button.addEventListener("click", action);
  return button;
}

async function json(route) {
  const response = await fetch(route, {cache: "no-store"});
  if (!response.ok) throw new Error("unavailable");
  return response.json();
}

async function openEpisode(episode, button, title) {
  const fresh = ++generation;
  pendingSeek = null;
  selected = null;
  player.pause();
  player.removeAttribute("src");
  player.load();
  syncTransport();
  for (const tab of $("episodes").children) tab.removeAttribute("aria-current");
  button.setAttribute("aria-current", "true");
  $("title").textContent = title;
  $("show").textContent = episode.show || "聆聽筆記";
  $("status").textContent = "正在讀取本機資料…";
  $("episode-meta").textContent = "";
  $("segments").replaceChildren();
  $("sections").replaceChildren();
  try {
    const path = `episode/${episode.id}/`;
    const data = await json(path + "data");
    if (fresh !== generation) return;
    if (data.version !== 1) throw new Error("unknown version");
    const references = new Map();
    const transcript = document.createDocumentFragment();
    for (const segment of data.segments) {
      const row = node("article", "", "segment");
      const source = timestamp(segment, () => jump(segment, row), "播放位置");
      source.title = `${clock(segment.start_ms)} – ${clock(segment.end_ms)}`;
      row.append(source, node("p", segment.raw_text));
      references.set(segment.id, {segment, row});
      transcript.append(row);
    }
    const notes = document.createDocumentFragment();
    for (const group of data.sections) {
      const section = node("section", "", "group");
      section.append(node("h3", names.get(group.id) || group.id));
      for (const entry of group.entries) {
        const article = node("article", "", "entry");
        if (entry.verification_status) {
          const label = claims.get(entry.verification_status) || "未查證";
          article.append(node("p", entry.speaker ? `${label} · ${entry.speaker}` : label, "annotation"));
        }
        article.append(node("p", entry.text));
        if (entry.ai_context) article.append(node("p", `AI 補充：${entry.ai_context}`, "annotation"));
        const citations = node("div", "", "citations");
        for (const id of entry.segment_ids) {
          const {segment, row} = references.get(id);
          citations.append(timestamp(segment, () => jump(segment, row)));
        }
        article.append(citations);
        section.append(article);
      }
      notes.append(section);
    }
    $("segments").replaceChildren(transcript);
    $("sections").replaceChildren(notes);
    $("episode-meta").textContent = `${data.segments.length} 段逐字稿`;
    player.src = path + "audio";
    syncTransport();
    $("status").textContent = "";
  } catch {
    if (fresh === generation) $("status").textContent = "無法讀取這集。請確認工作區已完成且未被其他指令鎖住。";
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
    $("episodes").firstElementChild?.click();
  } catch {
    $("status").textContent = "無法讀取單集列表。請重新從終端機開啟預覽網址。";
  }
}

start();
