// 画面で使う小さなアイコン（線で描く SVG。色は文字色に従う）。
import { html } from "../vendor/preact-htm.module.js";

export const ICON_PATHS = {
  basic: "M4 6h10M18 6h2M4 12h4M12 12h8M4 18h12M20 18h0M14 4v4M8 10v4M16 16v4",
  workflow: "M5 7h4v4H5zM15 4h4v4h-4zM15 14h4v4h-4zM9 9h3l3-3M12 9l3 7",
  jobs: "M8 6h12M8 12h12M8 18h12M4 6h.01M4 12h.01M4 18h.01",
  gantt: "M4 5h8M7 10h9M10 15h8M6 20h6M3 3v18",
  analysis: "M4 20V10M10 20V4M16 20v-7M21 20H3",
  undo: "M9 14L4 9l5-5M4 9h10a6 6 0 010 12h-3",
  redo: "M15 14l5-5-5-5M20 9H10a6 6 0 000 12h3",
  save: "M5 4h11l3 3v13H5zM8 4v5h7V4M8 20v-6h8v6",
  sun: "M12 8a4 4 0 100 8 4 4 0 000-8zM12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4",
  moon: "M20 14.5A8 8 0 019.5 4 8 8 0 1020 14.5z",
  auto: "M12 3a9 9 0 100 18zM12 3a9 9 0 010 18",
  plus: "M12 5v14M5 12h14",
  copy: "M9 9h11v11H9zM5 15H4V4h11v1",
  trash: "M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3",
  filter: "M4 5h16l-6 8v6l-4-2v-4z",
  calendar: "M4 5h16v15H4zM4 10h16M9 3v4M15 3v4",
  today: "M12 3v18M8 7l4-4 4 4",
  fit: "M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5",
  alert: "M12 3l10 18H2zM12 10v4M12 17h.01",
  check: "M5 12l4 4 10-10",
  edit: "M4 20h4L19 9l-4-4L4 16zM14 6l4 4",
  arrow_left: "M19 12H5M11 6l-6 6 6 6",
  clock: "M12 3a9 9 0 100 18 9 9 0 000-18zM12 7v5l3 3",
  layers: "M12 3l9 5-9 5-9-5zM3 13l9 5 9-5",
  flag: "M5 21V4M5 4h11l-2 4 2 4H5",
  pin: "M12 17v5M8 3h8l-1 6 3 4H6l3-4z",
  people: "M9 11a4 4 0 100-8 4 4 0 000 8zM2 21v-1a6 6 0 0112 0v1M16 3a4 4 0 010 8M22 21v-1a6 6 0 00-4-5.6",
};

export function Icon({ name, size = 16 }) {
  return html`<svg class="icon" width=${size} height=${size} viewBox="0 0 24 24" aria-hidden="true"
    fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
    <path d=${ICON_PATHS[name]} /></svg>`;
}
