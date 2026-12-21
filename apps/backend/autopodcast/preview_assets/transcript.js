import {clock, node, timestampButton} from "./view.js";

export function renderTranscript(segments, seekTo) {
  const content = document.createDocumentFragment();
  const rows = new Map();
  let selected = null;

  function jumpTo(id) {
    const target = rows.get(id);
    if (selected) {
      selected.row.classList.remove("active");
      selected.button.removeAttribute("aria-current");
    }
    selected = target;
    target.row.classList.add("active");
    target.button.setAttribute("aria-current", "location");
    target.row.scrollIntoView({block: "nearest"});
    seekTo(target.segment.start_ms);
  }

  for (const segment of segments) {
    const row = node("article", "", "segment");
    const button = timestampButton(segment, () => jumpTo(segment.id), "播放位置");
    button.title = `${clock(segment.start_ms)} – ${clock(segment.end_ms)}`;
    row.append(button, node("p", segment.raw_text));
    rows.set(segment.id, {segment, row, button});
    content.append(row);
  }
  return {content, jumpTo};
}
