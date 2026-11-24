import {apiURL, appURL, fetchJSON} from './api.js';
import {esc} from './ui.js';

function fullDiffURL(options) {
  const params = new URLSearchParams({
    type: 'diff', mode: 'intra', turn: options.turn, path: options.path, run: options.run,
  });
  return appURL(`/file.html?${params}`);
}

function cell(row, side) {
  const kind = row[`${side}_kind`] || 'empty';
  return `<div class="diff-cell ${esc(kind)}"><span class="line-no">${row[`${side}_no`] ?? ''}</span><span class="line-text">${esc(row[`${side}_text`] || '')}</span></div>`;
}

function nonTextSide(name, value) {
  if (!value.exists) return `<div class="empty-panel">${esc(name)}在本轮结束时不存在该文件</div>`;
  return `<div class="empty-panel"><div>${esc(name)}为非文本文件</div><a class="primary-button" href="${esc(appURL(value.raw_url))}" target="_blank" rel="noreferrer">打开文件</a></div>`;
}

function formatWarnings(payload) {
  const left = payload.left.format_warning;
  const right = payload.right.format_warning;
  if (!left && !right) return '';
  return `<div class="diff-format-warnings"><div class="diff-format-warning-slot">${left ? `<div class="format-warning">${esc(left)}</div>` : ''}</div><div class="diff-format-warning-slot">${right ? `<div class="format-warning">${esc(right)}</div>` : ''}</div></div>`;
}

function markdownPreviews(payload, options) {
  if (!/\.(md|markdown)$/i.test(options.path)) return '';
  const links = [['left', 'before'], ['right', 'after']].filter(([side]) => payload[side].exists).map(([side, version]) => {
    const params = new URLSearchParams({type: 'preview', run: options.run, turn: options.turn, path: options.path, version});
    return `<a class="ghost-button" href="${esc(appURL(`/file.html?${params}`))}">预览${esc(payload.labels[side])} ↗</a>`;
  }).join('');
  return links ? `<nav class="file-preview-toolbar" aria-label="Markdown 文件预览">${links}</nav>` : '';
}

export async function renderSideBySideDiff(container, options) {
  if (!container) return;
  container.innerHTML = '<div class="diff-viewer"><div class="unavailable">正在计算文件差异…</div></div>';
  const params = {mode: 'intra', run: options.run, turn: options.turn, path: options.path};

  try {
    const payload = await fetchJSON(apiURL('/api/file/diff', params));
    container.innerHTML = `<section class="diff-viewer"><header class="diff-head"><div><div class="file-viewer-title">${esc(options.path)}</div></div>${options.full ? '' : `<a class="primary-button" href="${esc(fullDiffURL(options))}">完整查看 ↗</a>`}</header>${markdownPreviews(payload, options)}<div class="diff-grid-head"><div>${esc(payload.labels.left)}</div><div>${esc(payload.labels.right)}</div></div><div class="diff-scroll${options.full ? ' full' : ''}" data-diff-body></div></section>`;
    const body = container.querySelector('[data-diff-body]');

    if (payload.textual) {
      body.innerHTML = payload.rows.length
        ? payload.rows.map(row => `<div class="diff-row">${cell(row, 'left')}${cell(row, 'right')}</div>`).join('')
        : '<div class="empty-panel">两侧文本内容一致</div>';
      body.insertAdjacentHTML('beforeend', formatWarnings(payload));
    } else {
      body.innerHTML = `<div class="binary-compare">${nonTextSide(payload.labels.left, payload.left)}${nonTextSide(payload.labels.right, payload.right)}</div>`;
    }
  } catch (error) {
    container.innerHTML = `<div class="diff-viewer"><div class="unavailable">无法生成差异：${esc(error.message)}</div></div>`;
  }
}
