// 画面の文言の翻訳。原文（日本語）をキーにして、locales/*.json と同じ辞書を使う。
//   tr("{n}件", { n: 3 })   // 差し込みは Python と同じ {名前}
// 規則（tests/test_web_i18n.py が確かめる）:
// - 文言は tr("…") の中に、二重引用符の文字列として書く
// - tr() はモジュールの読み込み時には呼ばない（辞書を読み込む前だから）。描画のときに呼ぶ

let catalog = {};
let language = "ja";

export function setCatalog(lang, entries) {
  language = lang || "ja";
  catalog = entries || {};
  document.documentElement.lang = language;
}

export function currentLanguage() { return language; }

export function tr(text, values) {
  const translated = catalog[text] || text;
  return values ? translated.replace(/\{(\w+)(?::[^}]*)?\}/g, (m, key) => (key in values ? values[key] : m)) : translated;
}

// Qt のメニューの文言（"保存(&S)"・"&Save"）から、ニーモニックの印を取り除く。
export function menuLabel(text) {
  return text.replace(/\(&.\)/g, "").replace(/&(.)/g, "$1");
}
