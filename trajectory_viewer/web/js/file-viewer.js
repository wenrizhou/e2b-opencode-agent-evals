import {apiURL, appURL, fetchJSON} from './api.js';
import {renderMarkdown} from './markdown-renderer.js';
import {esc, formatBytes} from './ui.js';

const TEXT_PAGE_SIZE = 120000;
const MARKDOWN_MAX_LINE_LENGTH = 20000;

function previewRequest(options, extra = {}) {
  if (options.taskEntryId) {
    return apiURL('/api/task/file/preview', {id: options.taskEntryId, path: options.path, ...extra});
  }
  return apiURL('/api/file/preview', {run: options.run, turn: options.turn, path: options.path, version: options.version, ...extra});
}
function fullFileURL(options) {
  const values = options.taskEntryId
    ? {type: 'task-preview', id: options.taskEntryId, path: options.path}
    : {type: 'preview', run: options.run, turn: options.turn, path: options.path, version: options.version};
  return appURL(`/file.html?${new URLSearchParams(values)}`);
}
function appendFormatWarning(container, message) {
  if (!message) return;
  const warning = document.createElement('div');
  warning.className = 'format-warning';
  warning.textContent = message;
  container.append(warning);
}

function renderTextPreview(body, payload, options) {
  const isMarkdown = /\.(md|markdown)$/i.test(options.path);
  const pre = document.createElement('pre');
  pre.className = 'file-preview-text';
  body.append(pre);

  let source = payload.text || '';
  let mode = 'preview';
  let markdown;
  let markdownWarning;
  let buttons = [];
  if (isMarkdown) {
    markdown = document.createElement('div');
    markdown.className = 'file-preview-markdown';
    body.prepend(markdown);
    const toolbar = document.createElement('div');
    toolbar.className = 'file-preview-toolbar';
    toolbar.setAttribute('role', 'group');
    toolbar.setAttribute('aria-label', 'Markdown 显示方式');
    toolbar.innerHTML = '<button type="button" class="ghost-button" data-file-view="preview" aria-pressed="true">预览</button><button type="button" class="ghost-button" data-file-view="source" aria-pressed="false">源码</button>';
    body.before(toolbar);
    markdownWarning = document.createElement('div');
    markdownWarning.className = 'format-warning';
    markdownWarning.textContent = '该文档包含过长的单行内容，已显示源码以保持页面流畅。';
    body.before(markdownWarning);
    buttons = [...toolbar.querySelectorAll('[data-file-view]')];
    buttons.forEach(button => button.addEventListener('click', () => {
      mode = button.dataset.fileView;
      updateContent();
      body.scrollTop = 0;
    }));
  }

  function updateContent() {
    if (isMarkdown) {
      // Extremely long lines can make the Markdown parser block the browser.
      const tooLong = source.split('\n').some(line => line.length > MARKDOWN_MAX_LINE_LENGTH);
      markdownWarning.hidden = !tooLong;
      buttons[0].disabled = tooLong;
      if (tooLong) mode = 'source';
    }
    const showMarkdown = isMarkdown && mode === 'preview';
    pre.hidden = showMarkdown;
    if (!showMarkdown) pre.textContent = source;
    if (markdown) {
      markdown.hidden = !showMarkdown;
      // Reparse the loaded document so fences, tables and references can span pages.
      if (showMarkdown) renderMarkdown(markdown, source);
    }
    buttons.forEach(button => button.setAttribute('aria-pressed', String(button.dataset.fileView === mode)));
  }

  updateContent();
  appendFormatWarning(body, payload.format_warning);
  let nextOffset = payload.next_offset;
  let totalChars = payload.total_chars;
  let loading = false;
  const note = document.createElement('button');
  note.type = 'button';
  note.className = 'load-more-note';
  function updateNote() {
    note.disabled = loading || nextOffset == null;
    note.textContent = nextOffset == null
      ? `完整内容 · ${totalChars.toLocaleString()} 字符`
      : loading ? '正在加载更多内容…' : '继续向下滚动或点击加载更多内容';
  }
  updateNote();
  body.append(note);

  async function loadMore() {
    if (loading || nextOffset == null) return;
    loading = true;
    updateNote();
    try {
      const next = await fetchJSON(previewRequest(options, {offset: nextOffset, limit: TEXT_PAGE_SIZE}));
      source += next.text || '';
      nextOffset = next.next_offset;
      totalChars = next.total_chars;
      const scrollTop = body.scrollTop;
      updateContent();
      body.scrollTop = scrollTop;
    } catch (error) {
      note.textContent = `加载失败：${error.message}，点击重试`;
      return;
    } finally {
      loading = false;
      note.disabled = nextOffset == null;
    }
    updateNote();
  }

  // Clicking also allows loading when rendered Markdown is too short to scroll.
  note.addEventListener('click', loadMore);
  body.addEventListener('scroll', () => {
    if (body.scrollTop + body.clientHeight >= body.scrollHeight - 140) loadMore();
  });
}

export async function renderFileViewer(container, options) {
  if(!container)return; container.innerHTML=`<div class="file-viewer"><div class="unavailable">正在读取 ${esc(options.path)}…</div></div>`;
  try {
    const payload=await fetchJSON(previewRequest(options,{limit:TEXT_PAGE_SIZE}));
    const rawURL=appURL(payload.raw_url);
    const versionLabel=payload.version||'任务输入';
    const integrityLabel=payload.integrity==='mismatch'?' · SHA256 不一致':'';
    container.innerHTML=`<section class="file-viewer"><header class="file-viewer-head"><div><div class="file-viewer-title">${esc(options.path)}</div><div class="muted small">${esc(versionLabel)} · ${esc(payload.source||'')}${payload.bytes?` · ${formatBytes(payload.bytes)}`:''}${integrityLabel}</div></div><div class="file-viewer-actions"><a class="ghost-button" href="${esc(rawURL)}" target="_blank" rel="noreferrer">原始文件</a>${options.full?'':`<a class="primary-button" href="${esc(fullFileURL(options))}">完整查看 ↗</a>`}</div></header><div class="file-preview-scroll${options.full?' full':''}" data-preview-body></div></section>`;
    const body=container.querySelector('[data-preview-body]');
    if(payload.kind==='text'){
      renderTextPreview(body, payload, options);
    } else if(payload.kind==='pdf') body.innerHTML=`<iframe class="file-preview-frame" src="${esc(rawURL)}" title="${esc(options.path)}"></iframe>`;
    else if(payload.kind==='image') body.innerHTML=`<img class="file-preview-image" src="${esc(rawURL)}" alt="${esc(options.path)}">`;
    else body.innerHTML=`<div class="unavailable">该文件为二进制格式，当前可打开原始文件查看。<br>${formatBytes(payload.bytes)}</div>`;
  } catch(error){ container.innerHTML=`<div class="file-viewer"><div class="unavailable">无法预览：${esc(error.message)}</div></div>`; }
}
