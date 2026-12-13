/* ============================================================================
   edesk v2 · fileicons.js — 文件类型图标映射（扩展名 → lucide 图标名）。

   批卅Δ 2026-10-04 从 editor.js 抽出全局共用（用户拍板：「这个图标的问题，
   我已经说过了，但是它的生效范围可能只是这个 Editor……你把它运用到那个桌面
   这里来，全局生效呀」）。Editor 页签/树、文件 App 行、桌面 tile 三处消费，
   一处维护。图标名全部在 icons.js 已入库（lucide 下载 + 用户批复的字母图标
   file-md / file-docx / file-pdf）；音频一栏例外，用 Tabler「file-music」（MIT，
   © Paweł Kuna，见 web/vendor/tabler/LICENSE），
   因为在库「file-audio」的耳机在 16px 真尺寸下糊成一团。图片一栏与未命中兜底
   用 lucide 本家 file-image / file-question（ISC，无新增许可）。
   规范 §1.1 素材要求同步改版：md/txt 烘焙位图（assets/md.png、file.png）退役，
   全桌面统一描边图标；FILES 行 / 桌面 tile 的图像 monitor 占位换 file-image。
   -------------------------------------------------------------------------- */

export const EXT_ICON = {
  md: 'file-md', markdown: 'file-md',
  doc: 'file-docx', docx: 'file-docx',
  pdf: 'file-pdf',
  txt: 'file-text', rst: 'file-text', log: 'file-text', nfo: 'file-text',
  json: 'file-json',
  py: 'file-code', js: 'file-code', ts: 'file-code', jsx: 'file-code',
  tsx: 'file-code', c: 'file-code', h: 'file-code', cpp: 'file-code',
  hpp: 'file-code', go: 'file-code', rs: 'file-code', java: 'file-code',
  kt: 'file-code', rb: 'file-code', php: 'file-code', swift: 'file-code',
  html: 'file-code', css: 'file-code', scss: 'file-code', less: 'file-code',
  xml: 'file-code', yaml: 'file-code', yml: 'file-code', toml: 'file-code',
  ini: 'file-code', cfg: 'file-code', conf: 'file-code',
  sh: 'file-terminal', bash: 'file-terminal', zsh: 'file-terminal',
  fish: 'file-terminal', bat: 'file-terminal', cmd: 'file-terminal',
  ps1: 'file-terminal',
  png: 'file-image', jpg: 'file-image', jpeg: 'file-image', gif: 'file-image',
  webp: 'file-image', bmp: 'file-image', ico: 'file-image', avif: 'file-image',
  tiff: 'file-image', svg: 'file-image',
  mp4: 'file-video', avi: 'file-video', mkv: 'file-video', mov: 'file-video',
  wmv: 'file-video', flv: 'file-video', webm: 'file-video',
  mp3: 'file-music', wav: 'file-music', flac: 'file-music', ogg: 'file-music',
  aac: 'file-music', wma: 'file-music', m4a: 'file-music',
  zip: 'file-archive', tar: 'file-archive', gz: 'file-archive',
  bz2: 'file-archive', xz: 'file-archive', '7z': 'file-archive',
  rar: 'file-archive',
  xls: 'file-spreadsheet', xlsx: 'file-spreadsheet', csv: 'file-spreadsheet',
  ods: 'file-spreadsheet', tsv: 'file-spreadsheet',
};

/* 无尾缀但身份明确的文件（对齐后端 files_fs.TEXT_NAMES）：兜底成问号就冤枉它们了。
   Makefile / Dockerfile 归 file-code（它们是源码，不是文档）。 */
export const NAME_ICON = {
  readme: 'file-text', license: 'file-text', copying: 'file-text',
  authors: 'file-text', contributors: 'file-text', changelog: 'file-text',
  notice: 'file-text', todo: 'file-text', notes: 'file-text',
  passwd: 'file-text', hosts: 'file-text',
  makefile: 'file-code', dockerfile: 'file-code',
};

/** 文件名 → 图标名：先查无尾缀知名件，再取尾缀查 EXT_ICON，
    两者都不命中才 file-question 兜底 —— 未知文件也有自己的图标，
    但「未知」不等于「和 txt 一样」。 */
export function fileIcon(name) {
  const base = String(name || '');
  const known = NAME_ICON[base.toLowerCase()];
  if (known) return known;
  const dot = base.lastIndexOf('.');
  const ext = dot > 0 ? base.slice(dot + 1).toLowerCase() : '';
  return EXT_ICON[ext] || 'file-question';
}
