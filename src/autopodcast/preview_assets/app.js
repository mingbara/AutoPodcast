"use strict";

const $ = (id) => document.getElementById(id);
const player = $("player");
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

function applySeek() {
  if (player.readyState < 1 || pendingSeek === null) return;
  player.currentTime = pendingSeek;
  pendingSeek = null;
  $("status").textContent = "";
}
player.addEventListener("loadedmetadata", applySeek);
player.addEventListener("error", () => {
  if (player.hasAttribute("src")) $("status").textContent = "無法播放此音訊。請確認瀏覽器支援此格式。";
});

function jump(segment, highlight) {
  if (selected) selected.classList.remove("active");
  selected = highlight;
  selected.classList.add("active");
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
  for (const tab of $("episodes").children) tab.removeAttribute("aria-current");
  button.setAttribute("aria-current", "true");
  $("title").textContent = title;
  $("show").textContent = episode.show || "LISTENING NOTES";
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
        for (const id of entry.segment_ids) {
          const {segment, row} = references.get(id);
          article.append(timestamp(segment, () => jump(segment, row)));
        }
        section.append(article);
      }
      notes.append(section);
    }
    $("segments").replaceChildren(transcript);
    $("sections").replaceChildren(notes);
    $("episode-meta").textContent = `${data.segments.length} 段逐字稿 · 引用連回原文`;
    player.src = path + "audio";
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
      const button = node("button", title, "episode-button");
      button.type = "button";
      if (episode.show) button.append(node("small", episode.show));
      button.addEventListener("click", () => openEpisode(episode, button, title));
      $("episodes").append(button);
    }
    $("episodes").firstElementChild?.click();
  } catch {
    $("status").textContent = "無法讀取單集列表。請重新從終端機開啟預覽網址。";
  }
}

start();
