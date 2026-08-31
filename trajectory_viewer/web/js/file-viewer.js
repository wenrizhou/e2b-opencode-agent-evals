import {apiURL, appURL, fetchJSON} from './api.js';
import {esc, formatBytes} from './ui.js';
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
export async function renderFileViewer(container, options) {
  if(!container)return; container.innerHTML=`<div class="file-viewer"><div class="unavailable">正在读取 ${esc(options.path)}…</div></div>`;
  try {
    const payload=await fetchJSON(previewRequest(options,{limit:120000}));
    const rawURL=appURL(payload.raw_url);
    const versionLabel=payload.version||'任务输入';
    const integrityLabel=payload.integrity==='mismatch'?' · SHA256 不一致':'';
    container.innerHTML=`<section class="file-viewer"><header class="file-viewer-head"><div><div class="file-viewer-title">${esc(options.path)}</div><div class="muted small">${esc(versionLabel)} · ${esc(payload.source||'')}${payload.bytes?` · ${formatBytes(payload.bytes)}`:''}${integrityLabel}</div></div><div class="file-viewer-actions"><a class="ghost-button" href="${esc(rawURL)}" target="_blank" rel="noreferrer">原始文件</a>${options.full?'':`<a class="primary-button" href="${esc(fullFileURL(options))}">完整查看 ↗</a>`}</div></header><div class="file-preview-scroll${options.full?' full':''}" data-preview-body></div></section>`;
    const body=container.querySelector('[data-preview-body]');
    if(payload.kind==='text'){
      const pre=document.createElement('pre'); pre.className='file-preview-text'; pre.textContent=payload.text||''; body.append(pre);
      appendFormatWarning(body, payload.format_warning);
      let nextOffset=payload.next_offset,loading=false; const note=document.createElement('div'); note.className='load-more-note'; note.textContent=nextOffset==null?`完整内容 · ${payload.total_chars.toLocaleString()} 字符`:'继续向下滚动加载完整内容'; body.append(note);
      body.addEventListener('scroll',async()=>{if(loading||nextOffset==null||body.scrollTop+body.clientHeight<body.scrollHeight-140)return; loading=true; note.textContent='正在加载更多内容…'; try{const next=await fetchJSON(previewRequest(options,{offset:nextOffset,limit:120000})); pre.textContent+=next.text||''; nextOffset=next.next_offset; note.textContent=nextOffset==null?`完整内容 · ${next.total_chars.toLocaleString()} 字符`:'继续向下滚动加载完整内容';}finally{loading=false;}});
    } else if(payload.kind==='pdf') body.innerHTML=`<iframe class="file-preview-frame" src="${esc(rawURL)}" title="${esc(options.path)}"></iframe>`;
    else if(payload.kind==='image') body.innerHTML=`<img class="file-preview-image" src="${esc(rawURL)}" alt="${esc(options.path)}">`;
    else body.innerHTML=`<div class="unavailable">该文件为二进制格式，当前可打开原始文件查看。<br>${formatBytes(payload.bytes)}</div>`;
  } catch(error){ container.innerHTML=`<div class="file-viewer"><div class="unavailable">无法预览：${esc(error.message)}</div></div>`; }
}
