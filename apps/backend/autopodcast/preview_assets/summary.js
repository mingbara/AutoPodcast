import {node, timestampButton} from "./view.js";

const names = new Map(Object.entries({
  tldr: "速讀", executive_summary: "摘要", detailed_summary: "詳細整理",
  key_points: "重點", references: "參考", critical_analysis: "分析",
  actionable_insights: "行動建議", open_questions: "待釐清問題",
  chapters: "章節", concepts: "概念", claims: "主張", quotes: "原文引文",
}));
const claims = new Map(Object.entries({speaker_claim: "講者主張", unverified: "未查證", inference: "推論"}));

export function renderSummary(sections, segmentsById, jumpTo) {
  const content = document.createDocumentFragment();
  for (const group of sections) {
    const section = node("section", "", "group");
    section.append(node("h3", names.get(group.id) || group.id));
    for (const entry of group.entries) {
      const article = node("article", "", "entry");
      if (entry.verification_status) {
        const label = claims.get(entry.verification_status) || "未查證";
        article.append(node("p", entry.speaker ? `${label} · ${entry.speaker}` : label, "annotation"));
      }
      article.append(node("p", entry.text));
      if (entry.translation) article.append(node("p", `AI 翻譯 · ${entry.translation}`, "annotation"));
      if (entry.ai_context) article.append(node("p", `AI 補充：${entry.ai_context}`, "annotation"));
      const citations = node("div", "", "citations");
      for (const id of entry.segment_ids) {
        citations.append(timestampButton(segmentsById.get(id), () => jumpTo(id)));
      }
      article.append(citations);
      section.append(article);
    }
    content.append(section);
  }
  return content;
}
